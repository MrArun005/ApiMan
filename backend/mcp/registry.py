"""Tools, resources and prompts, and how a module declares them (docs/mcp.md → Adding tools).

A tools module is any backend/mcp/tools_<name>.py: it is imported when the server starts, and each @tool in it is
offered to AI apps. Nothing else has to change:

    from .registry import obj, text, tool

    @tool("count_requests", "How many requests a collection has.",
          input=obj(required=["collection"], collection=text("Collection name or id")),
          output=obj(requests={"type": "integer"}), read_only=True)
    def count_requests(ctx, args):
        _, col = ctx.app.find_collection(args.get("collection"))
        return {"requests": sum(1 for _ in walk(col.get("item")))}

A handler gets the call's Context (context.py) and the validated arguments, and returns any JSON value (an object where
it declares an output schema). A ValueError (or any exception) becomes an error the assistant reads. Whatever it
returns is masked by protocol.py before it leaves; a handler that used a secret also names it with ctx.hide(value).
"""
import importlib
import pkgutil
import re
import threading
from dataclasses import dataclass, field

NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,128}")


def obj(required=(), **props):
    """A JSON Schema object with these properties and nothing else."""
    return {"type": "object", "properties": props, "additionalProperties": False, **({"required": list(required)} if required else {})}


def text(description):
    return {"type": "string", "description": description}


def number(description):
    return {"type": "number", "description": description}


@dataclass
class Tool:
    name: str
    description: str
    handler: object
    input: dict
    output: dict = None
    title: str = None
    read_only: bool = False     # it changes nothing, here or anywhere
    destructive: bool = True    # (when not read-only) it may delete or overwrite, not only add
    idempotent: bool = False    # calling it again with the same arguments changes nothing more
    open_world: bool = True     # it reaches beyond this computer's ApiMan data (the network, other programs)

    def listing(self, with_output=True):
        out = {"name": self.name, **({"title": self.title} if self.title else {}), "description": self.description, "inputSchema": self.input}
        if self.output and with_output:
            out["outputSchema"] = self.output
        out["annotations"] = {**({"title": self.title} if self.title else {}), "readOnlyHint": self.read_only,
                              "destructiveHint": False if self.read_only else self.destructive,
                              "idempotentHint": True if self.read_only else self.idempotent, "openWorldHint": self.open_world}
        return out


@dataclass
class Resource:
    """A fixed resource (uri) or a family of them (template "apiman://runs/{id}", with list() naming the current ones).
    read(ctx, uri, arg) returns a JSON value or text; arg is the template's {…} part, decoded."""
    uri: str
    name: str
    description: str
    read: object
    title: str = None
    mime: str = "application/json"
    template: bool = False
    list: object = None  # template only: list(ctx) -> [(arg, name, description)]


@dataclass
class Prompt:
    name: str
    description: str
    build: object  # build(ctx, args) -> text of the user message, or a list of messages
    title: str = None
    arguments: list = field(default_factory=list)  # [{"name", "description", "required"}]


class Registry:
    def __init__(self):
        self.tools, self.resources, self.prompts = {}, [], {}

    def tool(self, name, description, input=None, output=None, **kw):
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"Tool name {name!r}: letters, digits, _ - . only, at most 128")
        if name in self.tools:
            raise ValueError(f"Two tools are called {name!r}")

        def add(handler):
            self.tools[name] = Tool(name, description, handler, input or obj(), output, **kw)
            return handler
        return add

    def resource(self, uri, name, description, **kw):
        def add(read):
            self.resources.append(Resource(uri, name, description, read, **kw))
            return read
        return add

    def prompt(self, name, description, arguments=(), **kw):
        def add(build):
            self.prompts[name] = Prompt(name, description, build, arguments=list(arguments), **kw)
            return build
        return add


REGISTRY = Registry()
tool, resource, prompt = REGISTRY.tool, REGISTRY.resource, REGISTRY.prompt
_LOADED = False
_LOAD_LOCK = threading.Lock()


def load():
    """Imports resources, prompts and every tools_*.py of this package, once: their decorators fill REGISTRY. Modules
    load in name order, so the lists AI apps get are in the same order every time (they cache them)."""
    global _LOADED
    with _LOAD_LOCK:
        if not _LOADED:
            pkg = importlib.import_module(__package__)
            names = sorted(m.name for m in pkgutil.iter_modules(pkg.__path__) if m.name.startswith("tools_"))
            for name in [*names, "resources", "prompts"]:
                importlib.import_module(f"{__package__}.{name}")
            _LOADED = True
    return REGISTRY


# ---------------------------------------------------------------- arguments against a tool's schema
TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool, "object": dict, "array": list}


def check_arguments(schema, args):
    """The first problem with a call's arguments, or None. Covers what tool schemas here use: required, unknown
    properties, and each property's type and enum; anything richer is the handler's to check."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    props = schema.get("properties") or {}
    for k in schema.get("required") or []:
        if k not in args or args[k] is None:
            return f"missing argument {k!r}"
    for k, v in args.items():
        if k not in props:
            if schema.get("additionalProperties") is False:
                return f"unknown argument {k!r} (arguments: {', '.join(props) or 'none'})"
            continue
        want = props[k].get("type")
        if v is None or want not in TYPES:
            continue
        if not isinstance(v, TYPES[want]) or (isinstance(v, bool) and want in ("number", "integer")):
            return f"argument {k!r} must be {'an' if want[0] in 'aio' else 'a'} {want}"
        if "enum" in props[k] and v not in props[k]["enum"]:
            return f"argument {k!r} must be one of {', '.join(map(str, props[k]['enum']))}"
    return None
