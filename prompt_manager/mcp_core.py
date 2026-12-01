"""Read-only MCP (JSON-RPC 2.0) core over the prompt store. Pure functions, no Flask."""
import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-03-26"
VAR_RE = re.compile(r"\[\[([A-Za-z0-9_ -]{1,64})\]\]")
MAX_VALUE = 8000
MAX_CONTENT = 16 * 1024
MAX_RESULT = 64 * 1024
TRUNC_NOTE = "\n[truncated]"


def variables(content: str) -> List[str]:
    """Ordered unique [[name]] placeholders."""
    return list(dict.fromkeys(VAR_RE.findall(content)))


def render(content: str, vals: Dict[str, str]) -> str:
    """Substitute [[name]] in one pass (values are never re-scanned)."""
    for k, v in vals.items():
        if not isinstance(v, str):
            raise ValueError(f"Value for '{k}' must be a string.")
        if len(v) > MAX_VALUE:
            raise ValueError(f"Value for '{k}' is longer than {MAX_VALUE} characters.")
    missing = [v for v in variables(content) if v not in vals]
    if missing:
        raise ValueError("Missing variables: " + ", ".join(missing))
    return VAR_RE.sub(lambda m: vals[m.group(1)], content)


def slug(name: str) -> str:
    """Lowercase, runs of non [a-z0-9] become one dash, trimmed."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "prompt"


def _slugs(prompts) -> Dict[str, Any]:
    """slug -> Prompt. Every member of a collision group gets a short hash of its own exact name,
    so a slug never depends on which other prompts exist (except by joining/leaving a group)."""
    groups: Dict[str, list] = {}
    for p in prompts:
        groups.setdefault(slug(p.name), []).append(p)
    out: Dict[str, Any] = {}
    for base, ps in groups.items():
        for p in ps:
            out[base if len(ps) == 1 else f"{base}-{hashlib.sha1(p.name.encode()).hexdigest()[:6]}"] = p
    return out


def _cap(text: str, limit: int) -> str:
    """Cut to `limit` UTF-8 bytes on a character boundary, with a note."""
    b = text.encode("utf-8")
    return text if len(b) <= limit else b[:limit].decode("utf-8", "ignore") + TRUNC_NOTE


class _BadParams(Exception):
    pass


def _ok(id_, result):
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _err(id_, code, message):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _obj(props: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


_RO = {"readOnlyHint": True}
TOOLS = [
    {
        "name": "search_prompts",
        "description": "Search saved prompt templates by text, category or tag.",
        "inputSchema": _obj({
            "query": {"type": "string", "description": "Text to look for in name, content, category or tags"},
            "category": {"type": "string"},
            "tag": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
        }),
        "annotations": _RO,
    },
    {
        "name": "get_prompt",
        "description": "Get one prompt template (content and [[variables]]) by name.",
        "inputSchema": _obj({"name": {"type": "string"}}, ["name"]),
        "annotations": _RO,
    },
    {
        "name": "render_prompt",
        "description": "Fill a prompt template's [[variables]] and return the text.",
        "inputSchema": _obj({
            "name": {"type": "string"},
            "variables": {"type": "object", "additionalProperties": {"type": "string"}},
        }, ["name"]),
        "annotations": _RO,
    },
    {
        "name": "suggest_prompts",
        "description": "Suggest prompt templates for a composer popover; the host fills them with render_prompt.",
        "inputSchema": _obj({
            "query": {"type": "string", "maxLength": 200},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
        }),
        "annotations": _RO,
    },
]


def _check_args(args: Any, schema: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(args, dict):
        raise _BadParams("arguments must be an object")
    props = schema["properties"]
    for k, v in args.items():
        if k not in props:
            raise _BadParams(f"unknown argument '{k}'")
        t = props[k]["type"]
        if t == "string" and not isinstance(v, str):
            raise _BadParams(f"'{k}' must be a string")
        if t == "string" and len(v) > props[k].get("maxLength", 10**9):
            raise _BadParams(f"'{k}' is too long")
        if t == "object" and not isinstance(v, dict):
            raise _BadParams(f"'{k}' must be an object")
        if t == "integer":
            lo, hi = props[k].get("minimum", 1), props[k].get("maximum", 50)
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise _BadParams(f"'{k}' must be an integer from {lo} to {hi}")
    for k in schema["required"]:
        if k not in args:
            raise _BadParams(f"missing argument '{k}'")
    return args


def _text(text: str, is_error: bool = False, structured: Optional[dict] = None) -> Dict[str, Any]:
    res: Dict[str, Any] = {"content": [{"type": "text", "text": _cap(text, MAX_RESULT - 1024)}]}
    if structured is not None:
        res["structuredContent"] = structured
    if is_error:
        res["isError"] = True
    if len(json.dumps(res, ensure_ascii=False).encode("utf-8")) > MAX_RESULT:  # final guard: keep the text, drop the table
        res.pop("structuredContent", None)
        res["content"][0]["text"] = _cap(text, MAX_RESULT // 2)
    return res


def _preview(content: str) -> str:
    s = " ".join(content.split())
    return s if len(s) <= 160 else s[:157] + "..."


def _filter(manager, a):
    """Prompts matching query/category/tag, sorted by name, cut to limit."""
    query = a.get("query", "")
    found = manager.search_prompts(query) if query else manager.list_prompts()
    cat, tag = a.get("category", "").lower(), a.get("tag", "").lower()
    if cat:
        found = [p for p in found if p.category.lower() == cat]
    if tag:
        found = [p for p in found if tag in (t.lower() for t in p.tags)]
    return sorted(found, key=lambda p: p.name)[: a.get("limit", 20)]


def _search(manager, a):
    found = _filter(manager, a)
    rows = [[p.name, p.category, ", ".join(p.tags), ", ".join(variables(p.content)), _preview(p.content)] for p in found]
    table = {"orrery": 1, "type": "table", "title": "Prompts",
             "columns": ["name", "category", "tags", "variables", "preview"], "rows": rows}
    # The host stores big tables as artifacts the model cannot read, so names go in the text too.
    names, size = [], 0
    for p in found:
        size += len(p.name.encode("utf-8")) + 2
        if size > 4096:
            break
        names.append(p.name)
    more = len(found) - len(names)
    text = f"{len(found)} prompts" + (": " + ", ".join(names) if names else "") + (f", … and {more} more" if more else "")
    return _text(text, structured=table)


def _get(manager, a):
    p = manager.get_prompt(a["name"])
    if p is None:
        return _text(f"Prompt '{a['name']}' not found.", is_error=True)
    head = (f"Name: {p.name}\nCategory: {p.category}\nTags: {', '.join(p.tags)}\n"
            f"Variables: {', '.join(variables(p.content))}\n\n")
    return _text(head + _cap(p.content, MAX_CONTENT))


def _render(manager, a):
    p = manager.get_prompt(a["name"])
    if p is None:
        return _text(f"Prompt '{a['name']}' not found.", is_error=True)
    try:
        return _text(_cap(render(p.content, a.get("variables", {})), MAX_CONTENT))
    except ValueError as e:
        return _text(str(e), is_error=True)


_VAR_NAME = re.compile(r"[A-Za-z0-9_ -]{1,64}")


def _suggest(manager, a):
    found = _filter(manager, {"query": a.get("query", ""), "limit": 10**6})
    slug_of = {p.name: s for s, p in _slugs(manager.list_prompts()).items()}
    items = []
    for p in found:
        vs = variables(p.content)
        if len(vs) > 10 or not all(_VAR_NAME.fullmatch(v) for v in vs):
            continue
        item = {"id": slug_of[p.name], "title": p.name[:120],
                "subtitle": f"{p.category} \u00b7 {_preview(p.content)[:60]}"[:200]}
        if vs:
            item["variables"] = vs
        item["fill"] = {"tool": "render_prompt", "args": {"name": p.name}}
        items.append(item)
        if len(items) >= a.get("limit", 8):
            break
    return _text(f"{len(items)} suggestions", structured={"orrery": 1, "type": "suggestions", "items": items})


_HANDLERS = {"suggest_prompts": _suggest, "search_prompts": _search, "get_prompt": _get, "render_prompt": _render}


def _tools_call(manager, params):
    tool = next((t for t in TOOLS if t["name"] == params.get("name")), None)
    if tool is None:
        raise _BadParams("unknown tool")
    args = _check_args(params.get("arguments", {}), tool["inputSchema"])
    return _HANDLERS[tool["name"]](manager, args)


def _prompts_list(manager):
    out = []
    for s, p in _slugs(manager.list_prompts()).items():
        out.append({
            "name": s, "title": p.name,
            "description": f"{p.category} · {', '.join(p.tags)}",
            "arguments": [{"name": v, "required": True} for v in variables(p.content)],
        })
    return {"prompts": out}


def _prompts_get(manager, params):
    p = _slugs(manager.list_prompts()).get(params.get("name"))
    if p is None:
        raise _BadParams("unknown prompt")
    args = params.get("arguments", {})
    if not isinstance(args, dict):
        raise _BadParams("arguments must be an object")
    try:
        text = _cap(render(p.content, args), MAX_CONTENT)
    except ValueError as e:
        raise _BadParams(str(e))
    return {"description": f"{p.category} · {', '.join(p.tags)}",
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}


def dispatch(msg: Any, manager) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC message. Returns the response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _err(None, -32600, "Invalid Request")
    if "id" not in msg:
        return None
    id_, method, params = msg["id"], msg["method"], msg.get("params", {})
    try:
        if method.startswith("notifications/"):
            return None
        if not isinstance(params, dict):
            raise _BadParams("params must be an object")
        if method == "initialize":
            return _ok(id_, {"protocolVersion": PROTOCOL_VERSION,
                             "capabilities": {"tools": {}, "prompts": {}},
                             "serverInfo": {"name": "prompt_manager", "version": "0.1.0"}})
        if method == "ping":
            return _ok(id_, {})
        if method == "tools/list":
            return _ok(id_, {"tools": TOOLS})
        if method == "tools/call":
            return _ok(id_, _tools_call(manager, params))
        if method == "prompts/list":
            return _ok(id_, _prompts_list(manager))
        if method == "prompts/get":
            return _ok(id_, _prompts_get(manager, params))
        return _err(id_, -32601, "Method not found")
    except _BadParams as e:
        return _err(id_, -32602, f"Invalid params: {e}")
    except Exception as e:  # never leak internals
        logger.error("mcp internal error: %s", type(e).__name__)
        return _err(id_, -32603, "Internal error")
