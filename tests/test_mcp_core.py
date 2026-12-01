import json
import pytest

from prompt_manager.mcp_core import dispatch, render, slug, variables
from prompt_manager.prompts import Prompt, PromptManager


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("PROMPT_MANAGER_FILE", str(tmp_path / "p.json"))
    m = PromptManager()
    m.add_prompt(Prompt("Welcome Msg", "Hello [[name]], welcome to [[place]]! [[name]]", "Greetings", ["hi", "tpl"]))
    m.add_prompt(Prompt("Welcome-Msg", "Plain text", "Other", []))
    m.add_prompt(Prompt("Big", "x" * 20000, "Misc", ["big"]))
    return m


def call(manager, method, params=None, id_=1):
    msg = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        msg["params"] = params
    return dispatch(msg, manager)


def tool(manager, name, args):
    return call(manager, "tools/call", {"name": name, "arguments": args})["result"]


def test_env_file_used(manager, tmp_path):
    assert (tmp_path / "p.json").exists()


def test_variables_ordered_unique():
    assert variables("[[b]] [[a]] [[b]] [[bad!]] [[with space]]") == ["b", "a", "with space"]


def test_render_and_missing():
    assert render("Hi [[n]]", {"n": "Bob"}) == "Hi Bob"
    with pytest.raises(ValueError, match="a, b"):
        render("[[a]] [[b]] [[c]]", {"c": "1"})


def test_render_no_recursion_and_value_limits():
    assert render("[[a]] [[b]]", {"a": "[[b]]", "b": "z"}) == "[[b]] z"
    with pytest.raises(ValueError):
        render("[[a]]", {"a": "x" * 8001})
    with pytest.raises(ValueError):
        render("[[a]]", {"a": 5})


def test_slug_basic():
    assert slug("  Hello, World!! ") == "hello-world"
    assert slug("!!!") == "prompt"


def slugs(m):
    return {p["title"]: p["name"] for p in call(m, "prompts/list")["result"]["prompts"]}


def test_slugs_stable_and_hashed_on_collision(manager):
    s = slugs(manager)
    assert s["Big"] == "big"
    assert s["Welcome Msg"] != s["Welcome-Msg"] and s["Welcome Msg"].startswith("welcome-msg-")
    manager.add_prompt(Prompt("welcome msg!", "third"))
    s2 = slugs(manager)
    assert s2["Big"] == "big"  # non-colliding untouched
    assert s2["Welcome Msg"] == s["Welcome Msg"] and s2["Welcome-Msg"] == s["Welcome-Msg"]
    assert len(set(s2.values())) == 4
    manager.add_prompt(Prompt("Zebra", "z"))
    assert {k: v for k, v in slugs(manager).items() if k != "Zebra"} == s2


def test_caps_are_bytes_cjk(manager):
    manager.add_prompt(Prompt("Cjk", "\u6f22" * 10000, "Misc"))  # 30000 bytes
    t = tool(manager, "get_prompt", {"name": "Cjk"})["content"][0]["text"]
    body = t.split("\n\n", 1)[1]
    assert body.endswith("[truncated]") and len(body.encode()) <= 16 * 1024 + 20
    assert "\ufffd" not in t
    p = call(manager, "prompts/get", {"name": "cjk"})["result"]["messages"][0]["content"]["text"]
    assert len(p.encode()) <= 16 * 1024 + 20 and p.endswith("[truncated]")


def test_search_text_lists_names_and_caps(manager):
    t = tool(manager, "search_prompts", {})["content"][0]["text"]
    assert t.startswith("3 prompts: ") and "Big" in t and "Welcome Msg" in t
    for i in range(60):
        manager.add_prompt(Prompt("N" * 120 + str(i), "c"))
    t = tool(manager, "search_prompts", {"limit": 50})["content"][0]["text"]
    assert "more" in t and len(t.encode()) < 4300


def test_initialize_ping_notifications(manager):
    r = call(manager, "initialize", {})["result"]
    assert r["protocolVersion"] == "2025-03-26"
    assert set(r["capabilities"]) == {"tools", "prompts"} and r["serverInfo"]["name"]
    assert call(manager, "ping")["result"] == {}
    assert dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"}, manager) is None
    assert dispatch({"jsonrpc": "2.0", "id": 3, "method": "notifications/cancelled"}, manager) is None


def test_tools_list_shape(manager):
    tools = call(manager, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["search_prompts", "get_prompt", "render_prompt", "suggest_prompts"]
    for t in tools:
        assert t["annotations"] == {"readOnlyHint": True}
        assert t["inputSchema"]["additionalProperties"] is False


def test_search_table(manager):
    r = tool(manager, "search_prompts", {"query": "welcome", "tag": "HI"})
    assert r["content"] == [{"type": "text", "text": "1 prompts: Welcome Msg"}]
    s = r["structuredContent"]
    assert s["orrery"] == 1 and s["type"] == "table" and s["title"] == "Prompts"
    assert s["columns"] == ["name", "category", "tags", "variables", "preview"]
    assert s["rows"] == [["Welcome Msg", "Greetings", "hi, tpl", "name, place",
                          "Hello [[name]], welcome to [[place]]! [[name]]"]]


def test_search_limit_category_preview(manager):
    assert len(tool(manager, "search_prompts", {})["structuredContent"]["rows"]) == 3
    assert len(tool(manager, "search_prompts", {"limit": 2})["structuredContent"]["rows"]) == 2
    assert len(tool(manager, "search_prompts", {"category": "misc"})["structuredContent"]["rows"]) == 1
    row = tool(manager, "search_prompts", {"query": "xxx"})["structuredContent"]["rows"][0]
    assert len(row[4]) <= 160


def test_get_prompt_and_truncation(manager):
    r = tool(manager, "get_prompt", {"name": "welcome msg"})
    t = r["content"][0]["text"]
    assert "Category: Greetings" in t and "Variables: name, place" in t and "isError" not in r
    big = tool(manager, "get_prompt", {"name": "Big"})["content"][0]["text"]
    assert big.endswith("[truncated]") and len(big) < 65536
    assert tool(manager, "get_prompt", {"name": "nope"})["isError"] is True


def test_render_prompt(manager):
    r = tool(manager, "render_prompt", {"name": "Welcome Msg", "variables": {"name": "A", "place": "B"}})
    assert r["content"][0]["text"] == "Hello A, welcome to B! A"
    r = tool(manager, "render_prompt", {"name": "Welcome Msg", "variables": {"name": "A"}})
    assert r["isError"] is True and "place" in r["content"][0]["text"]


def test_prompts_get(manager):
    sl = slugs(manager)
    r = call(manager, "prompts/get", {"name": sl["Welcome-Msg"]})["result"]
    assert r["messages"] == [{"role": "user", "content": {"type": "text", "text": "Plain text"}}]
    r = call(manager, "prompts/get", {"name": sl["Welcome Msg"], "arguments": {"name": "A", "place": "B"}})["result"]
    assert r["messages"][0]["content"]["text"] == "Hello A, welcome to B! A"
    assert "Greetings" in r["description"]
    lst = {p["title"]: p for p in call(manager, "prompts/list")["result"]["prompts"]}
    assert lst["Welcome Msg"]["description"] == "Greetings \u00b7 hi, tpl"
    assert lst["Welcome Msg"]["arguments"] == [{"name": "name", "required": True}, {"name": "place", "required": True}]


def test_errors(manager):
    assert call(manager, "nope")["error"]["code"] == -32601
    assert call(manager, "prompts/get", {"name": "missing"})["error"]["code"] == -32602
    assert call(manager, "prompts/get", {"name": slugs(manager)["Welcome Msg"]})["error"]["code"] == -32602
    assert call(manager, "tools/call", {"name": "nope"})["error"]["code"] == -32602
    assert call(manager, "tools/call", {"name": "get_prompt", "arguments": {"name": "x", "extra": 1}})["error"]["code"] == -32602
    assert call(manager, "tools/call", {"name": "get_prompt", "arguments": {}})["error"]["code"] == -32602
    assert call(manager, "tools/call", {"name": "search_prompts", "arguments": {"limit": 99}})["error"]["code"] == -32602
    assert call(manager, "tools/list", [1])["error"]["code"] == -32602
    assert dispatch("junk", manager)["error"]["code"] == -32600


def test_internal_error_is_generic():
    class Boom:
        def list_prompts(self):
            raise RuntimeError("secret path /etc/x")

    r = call(Boom(), "prompts/list")
    assert r["error"] == {"code": -32603, "message": "Internal error"}
    assert "secret" not in json.dumps(r)


def suggest(m, args=None):
    return tool(m, "suggest_prompts", args or {})


def test_suggest_shape(manager):
    r = suggest(manager, {"query": "welcome"})
    assert r["content"] == [{"type": "text", "text": "2 suggestions"}]
    s = r["structuredContent"]
    assert s["orrery"] == 1 and s["type"] == "suggestions"
    sl = slugs(manager)
    first = s["items"][0]
    assert first["id"] == sl["Welcome Msg"] and first["title"] == "Welcome Msg"
    assert first["subtitle"].startswith("Greetings \u00b7 Hello [[name]]") and len(first["subtitle"]) <= 200
    assert first["variables"] == ["name", "place"]  # order of first appearance
    assert first["fill"] == {"tool": "render_prompt", "args": {"name": "Welcome Msg"}}
    assert "variables" not in s["items"][1]  # none -> omitted


def test_suggest_limit_and_skip_rule(manager):
    for i in range(25):
        manager.add_prompt(Prompt(f"P{i:02d}", "c"))
    assert len(suggest(manager)["structuredContent"]["items"]) == 8
    assert len(suggest(manager, {"limit": 20})["structuredContent"]["items"]) == 20
    manager.add_prompt(Prompt("Many", " ".join(f"[[v{i}]]" for i in range(11))))
    manager.add_prompt(Prompt("Many ok", " ".join(f"[[v{i}]]" for i in range(10))))
    titles = [i["title"] for i in suggest(manager, {"query": "many", "limit": 20})["structuredContent"]["items"]]
    assert titles == ["Many ok"]


def test_suggest_bad_args(manager):
    for args in ({"x": 1}, {"limit": 21}, {"limit": 0}, {"query": "x" * 201}, {"query": 5}):
        assert call(manager, "tools/call", {"name": "suggest_prompts", "arguments": args})["error"]["code"] == -32602


def test_render_without_variables(manager):
    r = tool(manager, "render_prompt", {"name": "Welcome-Msg"})
    assert r["content"][0]["text"] == "Plain text" and "isError" not in r
    r = tool(manager, "render_prompt", {"name": "Welcome-Msg", "variables": {}})
    assert r["content"][0]["text"] == "Plain text"
