"""The public surface of a Java library, from `javap -public` output of its jar.

```
public class com.x.ObjectMapper extends com.x.core.ObjectCodec {     -> kinds[com.x.ObjectMapper] = class
  public com.x.ObjectMapper();                                       -> signatures[com.x.ObjectMapper] = ()
  public <T> T readValue(java.lang.String, java.lang.Class<T>);      -> kinds[...readValue] = function,
                                                                        signatures[...readValue] = (String, Class<T>) -> T
  public static final com.x.Feature INDENT;                          -> kinds[...INDENT] = attribute
```

Packages are `module`s and the package all classes share is the import root, so the Python listing
(`TargetLibrarySurface.prompt_listing`) shows a Java library the same way: root package first.
"""

from __future__ import annotations

import re

from models.research import TargetLibrarySurface

_CLASS = re.compile(
    r"^public (?:(?:abstract|final|static|strictfp) )*(?P<kind>class|interface|enum|@interface) "
    r"(?P<name>[\w.$]+)(?:<.*?>)?(?: extends (?P<parent>[\w.$]+))?.*\{\s*$"
)
_MEMBER = re.compile(r"^\s+public (?P<rest>.+);\s*$")
_METHOD = re.compile(r"^(?P<head>.*?)(?P<name>[\w$]+)\((?P<params>.*)\)(?: throws .*)?$")
_MODIFIERS = re.compile(r"^(?:(?:static|final|abstract|synchronized|native|default|transient|volatile|strictfp) )*")
_TYPE_PARAMS = re.compile(r"^<.*?> ")
_EXCEPTION_SUFFIXES = ("Exception", "Error", "Throwable")
#: Overloads listed per method; the rest are in the jar's sources.
_MAX_OVERLOADS = 3


def common_package(class_names: list[str]) -> str:
    """The longest package prefix every class shares."""
    packages = [name.rsplit(".", 1)[0].split(".") for name in class_names if "." in name]
    if not packages:
        return ""
    shared = packages[0]
    for parts in packages[1:]:
        length = 0
        while length < min(len(shared), len(parts)) and shared[length] == parts[length]:
            length += 1
        shared = shared[:length]
    return ".".join(shared)


def _short(text: str, package: str) -> str:
    """Types without `java.lang.` and without the declaring class's own package."""
    text = text.replace("java.lang.", "")
    return re.sub(rf"\b{re.escape(package)}\.(?=[A-Z])", "", text) if package else text


def surface_from_javap(coordinate: str, version: str | None, javap_output: str) -> TargetLibrarySurface:
    kinds: dict[str, str] = {}
    overloads: dict[str, list[str]] = {}
    current: str | None = None
    package = ""
    classes: list[str] = []
    for line in javap_output.splitlines():
        if header := _CLASS.match(line):
            current = header["name"].replace("$", ".")
            package = current.rsplit(".", 1)[0]
            parent = header["parent"] or ""
            exception = current.endswith(_EXCEPTION_SUFFIXES) or parent.endswith(_EXCEPTION_SUFFIXES)
            kinds[current] = "exception" if exception else "class"
            kinds.setdefault(package, "module")
            classes.append(current)
            continue
        if current is None or line.strip() == "}":
            current = None if line.strip() == "}" else current
            continue
        member = _MEMBER.match(line)
        if member is None:
            continue
        rest = member["rest"]
        static = rest.startswith("static ")
        rest = _TYPE_PARAMS.sub("", _MODIFIERS.sub("", rest))
        method = _METHOD.match(rest)
        if method is None:
            field = rest.split(" = ", 1)[0].rsplit(" ", 1)[-1]
            kinds[f"{current}.{field}"] = "attribute"
            continue
        params = _short(method["params"], package)
        returns = _short(method["head"].strip(), package)
        if (method["head"] + method["name"]).replace("$", ".") == current:
            overloads.setdefault(current, []).append(f"({params})")
            continue
        path = f"{current}.{method['name']}"
        kinds[path] = "function"
        overloads.setdefault(path, []).append(f"({params}) -> {returns}" + ("  [static]" if static else ""))
    signatures = {path: " | ".join(found[:_MAX_OVERLOADS]) for path, found in overloads.items()}
    root = common_package(classes)
    # A library's entry points are its large facades (ObjectMapper, JsonNode): list classes by public method count.
    rank: dict[str, int] = {}
    for path, kind in kinds.items():
        if kind == "function":
            owner = path.rsplit(".", 1)[0]
            rank[owner] = rank.get(owner, 0) + 1
    return TargetLibrarySurface(
        distribution=coordinate,
        installed_version=version,
        import_roots=[root] if root else [],
        kinds=kinds,
        signatures=signatures,
        rank=rank,
    )
