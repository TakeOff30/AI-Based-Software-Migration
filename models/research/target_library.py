from collections import Counter
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field


class TargetLibrarySurface(BaseModel):
    """Public API of one target library as installed in the test environment.

    `kinds` maps every qualified name the walk reached (modules, their members, and the members
    of their classes) to `module`, `class`, `exception`, `function` or `attribute`. `origins`
    names where a class or function is defined (`any_llm.api.completion` for `any_llm.completion`).
    Too large for the blackboard (openai: 254k names, 63 MB): it is saved to a file and the
    blackboard keeps a `TargetLibrary`.
    """

    distribution: str
    requested_version: str | None = None
    installed_version: str | None = None
    import_roots: list[str] = Field(default_factory=list)
    kinds: dict[str, str] = Field(default_factory=dict)
    signatures: dict[str, str] = Field(default_factory=dict)
    origins: dict[str, str] = Field(default_factory=dict)
    #: Optional weight per class: higher is listed first within its module (Java: its public method count).
    rank: dict[str, int] = Field(default_factory=dict)

    #: A method name found on more classes than this is inherited boilerplate and is not listed.
    COMMON_METHOD_CLASSES: ClassVar[int] = 4
    SIGNATURE_CHARS: ClassVar[int] = 160

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> "TargetLibrarySurface":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def kind(self, path: str) -> str | None:
        return self.kinds.get(path)

    def prompt_listing(self, max_chars: int) -> str:
        """The public surface as indented text, root module first, cut at `max_chars`.

        ```
        any-llm-sdk 1.12.1: import any_llm
        exceptions: any_llm.AnyLLMError, any_llm.ProviderError, ...
        any_llm
          def completion(model: str, messages: list[...], *, provider: ... = None, ...)
          class AnyLLM(api_key: 'str | None' = None, ...)
            .create(provider: str, api_key: str | None = None, ...)
        ```

        Listed once each, under the shallowest public module: classes and functions defined in
        the library. Left out: private modules, names a module only imports (`typing.Callable`),
        and methods inherited from outside the library or common to many classes.
        """
        version = self.installed_version or self.requested_version or "?"
        lines = [f"{self.distribution} {version}: import {', '.join(self.import_roots) or '?'}"]
        exceptions = self._public_exceptions()
        if exceptions:
            lines.append("exceptions: " + ", ".join(exceptions))
        used = sum(len(line) + 1 for line in lines)
        shown: set[str] = set()
        common = self._common_method_names()
        modules = sorted(
            (p for p, k in self.kinds.items() if k == "module" and not _private(p)), key=lambda p: (p.count("."), p)
        )
        for position, module in enumerate(modules):
            for line in self._module_block(module, shown, common):
                if used + len(line) + 1 > max_chars:
                    lines.append(
                        f"... cut here; {len(modules) - position} modules not (fully) listed: read or grep the "
                        "installed package files."
                    )
                    return "\n".join(lines)
                lines.append(line)
                used += len(line) + 1
        return "\n".join(lines)

    def _own(self, path: str) -> bool:
        """Defined in this library, or of unknown origin."""
        origin = self.origins.get(path)
        return origin is None or origin.split(".", 1)[0] in self.import_roots

    def _signature(self, path: str) -> str:
        signature = self.signatures.get(path, "")
        return signature if len(signature) <= self.SIGNATURE_CHARS else signature[: self.SIGNATURE_CHARS] + "...)"

    def _children(self, owner: str) -> list[str]:
        prefix = owner + "."
        return sorted(p for p in self.kinds if p.startswith(prefix) and "." not in p[len(prefix):])

    def _module_block(self, module: str, shown: set[str], common: set[str]) -> list[str]:
        block: list[str] = []
        # An alias (`openai.Client`) must not take the place of the name the class has (`OpenAI`).
        own_name_first = sorted(
            self._children(module),
            key=lambda p: (p.rsplit(".", 1)[1] != self.origins.get(p, p).rsplit(".", 1)[1], -self.rank.get(p, 0)),
        )
        for path in own_name_first:
            kind = self.kinds[path]
            if kind not in ("function", "class") or not self._own(path):
                continue
            identity = self.origins.get(path, path)
            if identity in shown:
                continue
            shown.add(identity)
            name = path.rsplit(".", 1)[1]
            if kind == "function":
                block.append(f"  def {name}{self._signature(path)}")
                continue
            block.append(f"  class {name}{self._signature(path)}")
            for member in self._children(path):
                member_name = member.rsplit(".", 1)[1]
                if self.kinds[member] == "function" and member_name not in common and self._own(member):
                    block.append(f"    .{member_name}{self._signature(member)}")
        return [module, *block] if block else []

    def _public_exceptions(self) -> list[str]:
        by_identity: dict[str, str] = {}
        for path, kind in sorted(self.kinds.items(), key=lambda item: (item[0].count("."), item[0])):
            if kind == "exception" and not _private(path) and self._own(path):
                by_identity.setdefault(self.origins.get(path, path), path)
        return sorted(by_identity.values())

    def _common_method_names(self) -> set[str]:
        classes = {p for p, k in self.kinds.items() if k in ("class", "exception")}
        counts = Counter(
            path.rsplit(".", 1)[1]
            for path, kind in self.kinds.items()
            if kind == "function" and path.rsplit(".", 1)[0] in classes
        )
        return {name for name, count in counts.items() if count > self.COMMON_METHOD_CLASSES}


def _private(path: str) -> bool:
    return any(part.startswith("_") for part in path.split("."))


class TargetLibrary(BaseModel):
    """What the blackboard keeps about one target library: enough for every prompt, plus where
    the full surface lies for the member check."""

    distribution: str
    requested_version: str | None = None
    installed_version: str | None = None
    import_roots: list[str] = Field(default_factory=list)
    #: `TargetLibrarySurface.prompt_listing` for the fixer, and a shorter one for the orchestrator.
    listing: str = ""
    summary: str = ""
    surface_file: str | None = None
