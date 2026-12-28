"""C header parser for extracting read-only firmware pin contracts."""

import re
from pathlib import Path
from typing import Optional

import yaml

from pinsync.schemas import PinContract, PinEntry

_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_IFNDEF_RE = re.compile(r"^\s*#\s*ifndef\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_DEFINE_RE = re.compile(
    r"^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.+?))?\s*$"
)
_NET_COMMENT_RE = re.compile(r"\bNET\s*:\s*([A-Za-z0-9_+\-]+)", re.IGNORECASE)


def _strip_block_comments_preserve_lines(text: str) -> str:
    """Replace /* ... */ block comments with spaces while keeping newlines intact."""

    def _replacer(match: re.Match[str]) -> str:
        return "".join("\n" if ch == "\n" else " " for ch in match.group(0))

    return _BLOCK_COMMENT_RE.sub(_replacer, text)


def _extract_net_name(comment_text: str) -> Optional[str]:
    """Extract an associated net name from an inline comment if present."""
    if not comment_text:
        return None
    net_match = _NET_COMMENT_RE.search(comment_text)
    if net_match:
        return net_match.group(1).strip()
    cleaned = comment_text.strip()
    return cleaned if cleaned else None


def parse_c_header(header_path: Path) -> PinContract:
    """Parse `#define` pin macros from a C header into a PinContract."""
    path = Path(header_path)
    if not path.exists():
        raise FileNotFoundError(f"Header file not found: {path}")
    if not path.is_file():
        raise ValueError(f"Header path is not a file: {path}")

    raw_text = path.read_text(encoding="utf-8")
    if not raw_text.strip():
        raise ValueError(f"Header file is empty: {path}")

    stripped_block = _strip_block_comments_preserve_lines(raw_text)
    lines = stripped_block.splitlines()

    entries: list[PinEntry] = []
    seen_ifndef_guards: set[str] = set()
    normalized_path = path.as_posix()

    for line_number, raw_line in enumerate(lines, start=1):
        # Extract inline `// ...` comment before stripping it for macro matching.
        code_part, _, comment_part = raw_line.partition("//")

        ifndef_match = _IFNDEF_RE.match(code_part)
        if ifndef_match:
            seen_ifndef_guards.add(ifndef_match.group(1))
            continue

        define_match = _DEFINE_RE.match(code_part)
        if not define_match:
            continue

        macro_name = define_match.group(1)
        macro_value = (define_match.group(2) or "").strip()

        # Ignore include guard macros (e.g. `#ifndef FOO_H` / `#define FOO_H`) and empty defines.
        if macro_name in seen_ifndef_guards or not macro_value:
            continue

        net_name = _extract_net_name(comment_part)
        entries.append(
            PinEntry(
                macro_name=macro_name,
                value=macro_value,
                net_name=net_name,
                file_path=normalized_path,
                line_number=line_number,
                locked=True,
            )
        )

    return PinContract(source_file=normalized_path, entries=entries)


def save_contract_yaml(contract: PinContract, out_path: Path) -> None:
    """Serialize a PinContract to a YAML file."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = contract.model_dump(mode="json")
    target.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
