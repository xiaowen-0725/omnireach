"""Zero-dependency YAML/JSON loader and serializer (uses PyYAML when present, pure stdlib fallback)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

try:
    import yaml as _pyyaml  # type: ignore
except Exception:
    _pyyaml = None


def _strip_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_single = False
    in_double = False
    escaped = False
    for ch in text:
        if escaped:
            cur.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_double:
            cur.append(ch)
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            cur.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            cur.append(ch)
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
                cur.append(ch)
            elif ch in "]}":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == sep and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _find_colon(text: str) -> int:
    in_single = False
    in_double = False
    depth = 0
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif not in_single and not in_double:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                if idx + 1 == len(text) or text[idx + 1].isspace():
                    return idx
    return -1


def _parse_scalar(val: str) -> Any:
    s = val.strip()
    if s == "" or s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        if s.startswith('"'):
            try:
                return json.loads(s)
            except Exception:
                return s[1:-1]
        return s[1:-1].replace("''", "'")
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in _split_top_level(inner, ",")]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for pair in _split_top_level(inner, ","):
            cidx = _find_colon(pair)
            if cidx > 0:
                k = str(_parse_scalar(pair[:cidx]))
                out[k] = _parse_scalar(pair[cidx + 1 :])
        return out
    if re.fullmatch(r"[+-]?\d+", s):
        try:
            return int(s)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?", s):
        try:
            return float(s)
        except ValueError:
            pass
    return s


def _prepare_lines(raw: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    lines = raw.splitlines()
    i = 0
    while i < len(lines):
        raw_line = lines[i]
        cleaned = _strip_comment(raw_line)
        stripped = cleaned.strip()
        if not stripped or stripped in ("---", "..."):
            i += 1
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        # Handle block scalars (| or >)
        cidx = _find_colon(stripped)
        if cidx > 0 and stripped[cidx + 1 :].strip() in ("|", ">", "|-", ">-"):
            mode = stripped[cidx + 1 :].strip()
            key_prefix = stripped[: cidx + 1]
            block_lines: list[str] = []
            block_indent: int | None = None
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if not nxt.strip():
                    block_lines.append("")
                    i += 1
                    continue
                n_indent = len(nxt) - len(nxt.lstrip(" "))
                if n_indent <= indent:
                    break
                if block_indent is None:
                    block_indent = n_indent
                block_lines.append(nxt[block_indent:])
                i += 1
            joiner = "\n" if mode.startswith("|") else " "
            text_val = joiner.join(block_lines).rstrip("\n")
            out.append((indent, f"{key_prefix} {json.dumps(text_val, ensure_ascii=False)}"))
            continue
        out.append((indent, stripped))
        i += 1
    return out


def _parse_block(lines: list[tuple[int, str]], pos: int, min_indent: int) -> tuple[Any, int]:
    if pos >= len(lines):
        return {}, pos
    indent, content = lines[pos]
    if indent < min_indent:
        return {}, pos

    if content.startswith("- ") or content == "-":
        arr: list[Any] = []
        base_indent = indent
        while pos < len(lines):
            cur_indent, cur_text = lines[pos]
            if cur_indent < base_indent:
                break
            if cur_indent > base_indent or not (cur_text.startswith("- ") or cur_text == "-"):
                break
            rest = cur_text[2:].strip() if cur_text.startswith("- ") else ""
            pos += 1
            if not rest:
                val, pos = _parse_block(lines, pos, base_indent + 1)
                arr.append(val)
            else:
                cidx = _find_colon(rest)
                if cidx > 0:
                    k = str(_parse_scalar(rest[:cidx]))
                    v_str = rest[cidx + 1 :].strip()
                    item_dict: dict[str, Any] = {}
                    if v_str:
                        item_dict[k] = _parse_scalar(v_str)
                    else:
                        sub_val, pos = _parse_block(lines, pos, base_indent + 2)
                        item_dict[k] = sub_val
                    if pos < len(lines) and lines[pos][0] > base_indent:
                        extra, pos = _parse_block(lines, pos, base_indent + 1)
                        if isinstance(extra, dict):
                            item_dict.update(extra)
                    arr.append(item_dict)
                else:
                    arr.append(_parse_scalar(rest))
        return arr, pos

    mapping: dict[str, Any] = {}
    base_indent = indent
    while pos < len(lines):
        cur_indent, cur_text = lines[pos]
        if cur_indent < base_indent:
            break
        if cur_indent > base_indent or cur_text.startswith("- ") or cur_text == "-":
            break
        cidx = _find_colon(cur_text)
        if cidx < 0:
            pos += 1
            continue
        key = str(_parse_scalar(cur_text[:cidx]))
        val_part = cur_text[cidx + 1 :].strip()
        pos += 1
        if val_part:
            mapping[key] = _parse_scalar(val_part)
        else:
            if pos < len(lines) and lines[pos][0] > base_indent:
                sub, pos = _parse_block(lines, pos, base_indent + 1)
                mapping[key] = sub
            else:
                mapping[key] = None
    return mapping, pos


def loads_data(raw: str) -> Any:
    stripped = raw.strip()
    if not stripped:
        return {}
    if stripped[0] in "{[":
        try:
            return json.loads(stripped)
        except Exception:
            pass
    if _pyyaml is not None:
        return _pyyaml.safe_load(raw) or {}
    prepared = _prepare_lines(raw)
    if not prepared:
        return {}
    parsed, _ = _parse_block(prepared, 0, 0)
    return parsed


def load_file(path: str | Path) -> Any:
    text = Path(path).read_text(encoding="utf-8")
    return loads_data(text)


def dumps_yaml(data: Any, indent: int = 0) -> str:
    if _pyyaml is not None:
        return _pyyaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    pad = " " * indent
    if isinstance(data, dict):
        if not data:
            return "{}"
        lines: list[str] = []
        for k, v in data.items():
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{k}:")
                lines.append(dumps_yaml(v, indent + 2))
            else:
                lines.append(f"{pad}{k}: {_format_scalar(v)}")
        return "\n".join(lines)
    if isinstance(data, list):
        if not data:
            return "[]"
        lines = []
        for item in data:
            if isinstance(item, dict) and item:
                first = True
                for k, v in item.items():
                    prefix = f"{pad}- " if first else f"{pad}  "
                    first = False
                    if isinstance(v, (dict, list)) and v:
                        lines.append(f"{prefix}{k}:")
                        lines.append(dumps_yaml(v, indent + 4))
                    else:
                        lines.append(f"{prefix}{k}: {_format_scalar(v)}")
            else:
                lines.append(f"{pad}- {_format_scalar(item)}")
        return "\n".join(lines)
    return f"{pad}{_format_scalar(data)}"


def _format_scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, list):
        return "[]"
    if isinstance(val, dict):
        return "{}"
    s = str(val)
    if any(c in s for c in ":\n#[]{}\"'") or s.strip() != s or not s:
        return json.dumps(s, ensure_ascii=False)
    return s
