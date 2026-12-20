from tests import prompt_debugger as pd


def test_extract_tool_calls_parses_bracket_tool_call_block():
    text = """
    [TOOL_CALL]
    {tool => "cli_tool", args => {
      --command "dir"
      --cwd "."
      --hint "列出目录"
    }}
    [/TOOL_CALL]
    """

    calls = pd._extract_tool_calls(text)

    assert calls
    assert calls[0]["name"] == "cli_tool"
    assert calls[0]["args"]["command"] == "dir"
    assert calls[0]["args"]["cwd"] == "."
    assert calls[0]["args"]["hint"] == "列出目录"


def test_extract_tool_calls_parses_simple_tool_call_block():
    text = """
    <tool_call>
    search_memory_tool
    query="test"
    </tool_call>
    """

    calls = pd._extract_tool_calls(text)

    assert calls
    assert calls[0]["name"] == "search_memory_tool"
    assert calls[0]["args"]["query"] == "test"


def test_prompt_debugger_suites_track_current_tool_names():
    shell = pd.TOOL_TEST_SUITES["shell_tools"]["scenarios"][0]
    memory_write = pd.TOOL_TEST_SUITES["memory_tools"]["scenarios"][0]
    memory_read = pd.TOOL_TEST_SUITES["memory_tools"]["scenarios"][1]
    search = pd.TOOL_TEST_SUITES["search_tools"]["scenarios"][0]
    task_dispatch = pd.TOOL_TEST_SUITES["dispatch_task_tool"]["scenarios"][0]
    task_list = pd.TOOL_TEST_SUITES["list_tasks_tool"]["scenarios"][0]

    assert shell["expected_tool"] == "cli_tool"
    assert memory_write["expected_tool"] == "record_learning_tool"
    assert memory_read["expected_tool"] == "search_memory_tool"
    assert search["expected_tool"] == "batch_web_search_tool"
    assert task_dispatch["expected_tool"] == "dispatch_task_tool"
    assert task_list["expected_tool"] == "list_tasks_tool"


def test_prompt_debugger_quick_verify_task_tools_registered():
    dispatch_result = pd._quick_verify_tool("dispatch_task_tool")
    list_result = pd._quick_verify_tool("list_tasks_tool")

    assert dispatch_result["registered"] is True
    assert dispatch_result["source"] == "Key_Tools"
    assert "agent_id" in dispatch_result["params"]
    assert "instruction" in dispatch_result["params"]
    assert "task_id" in dispatch_result["params"]
    assert list_result["registered"] is True
    assert list_result["source"] == "Key_Tools"
    assert "task_id" in list_result["params"]
