"""Application-defined completion criteria for durable repository tasks."""

from dataclasses import asdict, dataclass
from pathlib import Path

from .sandbox import sensitive


@dataclass(frozen=True)
class CompletionRequirements:
    category: str
    artifacts: tuple[str, ...]
    sources: tuple[str, ...]
    commands: tuple[str, ...] = ()

    def configure(self, sandbox):
        if self.category not in {"code_understanding", "test_repair"} or not self.sources:
            raise ValueError("Specify a supported task category and its source files")
        if self.category == "code_understanding" and (not self.artifacts or self.commands):
            raise ValueError("Code understanding requires a report and source reads")
        if self.category == "test_repair" and not self.commands:
            raise ValueError("Test repair requires configured test commands")
        for group in (self.artifacts, self.sources, self.commands):
            if isinstance(group, str) or not all(isinstance(item, str) and item for item in group):
                raise ValueError("Expected a sequence of names")
        for name in (*self.artifacts, *self.sources):
            path = Path(name)
            if not path.parts or path.is_absolute() or ".." in path.parts or any(sensitive(p) for p in path.parts):
                raise ValueError(f"Invalid workspace path: {name}")
        config = asdict(self)
        config["commands"] = {name: list(sandbox.command(name)) for name in self.commands}
        return config


def source_versions(paths, sandbox, snapshot):
    versions = {}
    for path in paths:
        try:
            resolved = str(sandbox.resolve_file(path))
            versions[path] = [resolved, snapshot[resolved]]
        except (OSError, ValueError, KeyError):
            versions[path] = None
    return versions


def missing_requirements(state, sandbox):
    config = state.get("requirements")
    if not config:
        return []
    missing = []
    for path in config["artifacts"]:
        try:
            present = bool(sandbox.read_file(path)["text"])
        except (ValueError, OSError):
            present = False
        if not present:
            missing.append(f"Provide a nonempty artifact: {path}")
    current = source_versions(config["sources"], sandbox, state["files"])
    if config["category"] == "code_understanding":
        for path, version in current.items():
            if not version or not any(e["valid"] and e.get("read_version") == version for e in state["evidence"]):
                missing.append(f"Read current source: {path}")
    for name, argv in config["commands"].items():
        latest = next((e for e in reversed(state["evidence"]) if e.get("command") == name), None)
        if not (
            latest
            and latest["valid"]
            and latest.get("exit_code") == 0
            and latest["argv"] == argv
            and latest["sources"] == current
            and all(current.values())
        ):
            missing.append(f"Pass test on current sources: {name}")
    return missing
