from durable_analyst.services.planner import TOOL_NAMES, TOOLS, build_system_prompt


def test_prompt_mentions_every_tool_and_the_budget() -> None:
    prompt = build_system_prompt(step=3, max_steps=12)
    for name in TOOL_NAMES:
        assert name in prompt
    assert "3 of 12 steps used" in prompt
    assert "9 remaining" in prompt


def test_prompt_orders_schema_before_query_before_code() -> None:
    prompt = build_system_prompt(0, 12)
    assert prompt.index("describe_schema") < prompt.index("run_sql")
    assert "run_sql before you compute with execute_code" in prompt


def test_tool_definitions_match_names_and_are_anthropic_format() -> None:
    assert [t["name"] for t in TOOLS] == list(TOOL_NAMES)
    for tool in TOOLS:
        assert {"name", "description", "input_schema"} <= tool.keys()
    run_sql = next(t for t in TOOLS if t["name"] == "run_sql")
    assert run_sql["input_schema"]["required"] == ["sql"]
