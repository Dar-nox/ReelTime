"""Load config.toml into plain dicts."""
import re
import tomllib
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config.toml"


def load(path: str | Path | None = None) -> dict:
    path = Path(path) if path else DEFAULT_PATH
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    for section in ("general", "cast", "bite", "shake", "reel"):
        cfg.setdefault(section, {})
    return cfg


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(round(v, 4)) if isinstance(v, float) else str(v)
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"can't write {type(v).__name__} to TOML")


def save_values(changes: dict, path: str | Path | None = None):
    """Update `{section: {key: value}}` in config.toml, keeping comments and layout.

    Only keys that already exist in the file are touched.
    """
    path = Path(path) if path else DEFAULT_PATH
    lines = path.read_text().splitlines(keepends=True)
    section, remaining = None, {s: dict(kv) for s, kv in changes.items()}
    key_re = re.compile(r"^(\s*)([A-Za-z0-9_]+)(\s*=\s*)(.*?)(\s*#.*)?(\r?\n)?$")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        m = key_re.match(line)
        if not m or section not in remaining or m.group(2) not in remaining[section]:
            continue
        value = remaining[section].pop(m.group(2))
        indent, key, eq, _, comment, nl = m.groups()
        lines[i] = f"{indent}{key}{eq}{_toml_value(value)}{comment or ''}{nl or ''}"
    missing = {s: kv for s, kv in remaining.items() if kv}
    if missing:
        raise KeyError(f"not in {path.name}: {missing}")
    text = "".join(lines)
    tomllib.loads(text)  # refuse to write a broken file
    path.write_text(text)
