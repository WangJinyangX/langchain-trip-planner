from app.services.assistant_intent import classify_assistant_intent


def test_multi_day_revision_requires_target_day():
    result = classify_assistant_intent("当天轻松一些", travel_days=3)

    assert result["operation"] == "propose_change"
    assert result["missing_slots"] == ["target_day"]
    assert result["confirmation_required"] is True


def test_single_day_revision_infers_only_day_and_extracts_patch():
    result = classify_assistant_intent("轻松一些，再增加火锅", travel_days=1)

    assert result["target_day"] == 0
    assert result["constraints_patch"]["pace"] == "relaxed"
    assert "meal_keyword" in result["constraints_patch"]


def test_hotel_recommendation_is_read_only_but_replacement_is_revision():
    recommendation = classify_assistant_intent("推荐附近酒店", travel_days=2)
    replacement = classify_assistant_intent("把第2天酒店换掉", travel_days=2)

    assert recommendation["intent"] == "recommend_hotel"
    assert recommendation["operation"] == "read_only"
    assert replacement["target_day"] == 1
    assert replacement["constraints_patch"]["replace_hotel"] is True


def test_out_of_range_day_is_clarified_instead_of_writing():
    result = classify_assistant_intent("把第4天调整轻松一些", travel_days=2)

    assert result["target_day"] is None
    assert result["missing_slots"] == ["target_day"]


def test_followup_day_prefix_keeps_original_operation_and_corrects_day():
    result = classify_assistant_intent("第2天；原调整需求：当天轻松一些", travel_days=3)
    assert result["target_day"] == 1
    assert result["constraints_patch"]["pace"] == "relaxed"
    assert result["confirmation_required"] is True


def test_chinese_two_digit_day_is_bounded():
    assert classify_assistant_intent("第二十一天轻松一点", 30)["target_day"] == 20
    assert classify_assistant_intent("第三十一天轻松一点", 30)["missing_slots"] == ["target_day"]


# Fixed conversational probes, scored on both routing and day resolution.
PROBES = [
    ("第二天别太累", 1), ("第二天多留点时间给故宫", 1),
    ("第二天想吃火锅", 1), ("第二天能不能加个公园", 1),
    ("第二天加一个景点，其他安排别动", 1), ("第一天安排一顿烤鸭", 0),
    ("第1天少走点路", 0), ("把第2天酒店换掉", 1),
    ("第二天少去一个景点", 1), ("第一天加入火锅", 0),
    ("当天轻松些", None), ("想吃火锅", None), ("第三天加个公园", None),
    ("第1天；原调整需求：第3天别太累", 0),
    ("第二天附近有火锅吗", "read"), ("酒店附近有火锅吗", "read"),
    ("故宫几点开门？", "read"), ("第二天想吃火锅，有什么推荐？", "read"),
    ("第二天行程轻松吗？", "read"), ("第二天不要调整", "read"),
    ("只想问怎么换酒店", "read"), ("第二天别加景点", "read"),
    ("第二天怎么少走路？", "read"), ("故宫是否需要预约", "read"),
    ("取消", "read"), ("推荐附近酒店", "read"),
]


def test_conversation_probes():
    for text, expected in PROBES:
        result = classify_assistant_intent(text, 2)
        if expected == "read":
            assert result["operation"] == "read_only" and not result["confirmation_required"], text
        else:
            assert result["operation"] == "propose_change" and result["confirmation_required"], text
            assert result["target_day"] == expected, text
            assert result["missing_slots"] == (["target_day"] if expected is None else []), text


def test_explicit_revision_does_not_invert_declined_preferences():
    from app.services.assistant_intent import revision_preferences
    assert revision_preferences("不想吃火锅，别换酒店，少走路") == {"pace": "relaxed"}


def test_meal_substitution_requires_confirmation_for_the_requested_day():
    for text in ("第二天不要再安排火锅，想吃素食", "第二天不想吃火锅，想吃素食", "第二天不想吃火锅，改为安排素食。"):
        result = classify_assistant_intent(text, 2)
        assert result["operation"] == "propose_change" and result["confirmation_required"], text
        assert result["target_day"] == 1 and result["constraints_patch"] == {"meal_keyword": "素食"}, text


def test_meal_substitution_does_not_override_a_question_or_cancellation():
    for text in ("不想吃火锅", "不想吃火锅，想吃素食，有什么推荐？", "不想吃火锅，想吃素食？",
                 "不想吃火锅，想吃素食，算了", "不想吃火锅，想吃素食，取消", "不想吃火锅，想吃素食，取消修改",
                 "不想吃火锅，想吃素食，有没有合适的",
                 "不想吃火锅，想吃素食，取消调整", "不想吃火锅，想吃素食，不要调整",
                 "想吃火锅，不想吃火锅", "不想吃火锅，不想吃素食", "取消安排火锅，想吃素食",
                 "别改，想吃素食", "只想问不想吃火锅，想吃素食"):
        result = classify_assistant_intent("第二天" + text, 2)
        assert result["operation"] == "read_only" and not result["confirmation_required"], text
        assert result["constraints_patch"] == {}, text
