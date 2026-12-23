"""Preconditioned byte-preserving INP helpers from MSX-Agent."""

import hashlib
import re
from fractions import Fraction


class InpPatchError(ValueError):
    pass


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _split_ending(line: bytes) -> tuple[bytes, bytes]:
    if line.endswith(b"\r\n"):
        return line[:-2], b"\r\n"
    if line.endswith((b"\r", b"\n")):
        return line[:-1], line[-1:]
    return line, b""


def _section_name(body: bytes) -> str | None:
    try:
        text = body.decode("latin-1")
    except UnicodeDecodeError:  # Latin-1 is total, kept as defensive fallback.
        return None
    match = re.match(r"^\s*\[([^\]]+)\]", text)
    return match.group(1).strip().upper() if match else None


def _patch_one_line(line: bytes, key: str, expected_old: str, new_value: str) -> tuple[bytes, str] | None:
    body, ending = _split_ending(line)
    text = body.decode("latin-1")
    semicolon = text.find(";")
    content = text if semicolon < 0 else text[:semicolon]
    comment = "" if semicolon < 0 else text[semicolon:]
    spans = list(re.finditer(r"\S+", content))
    key_parts = key.split()
    if len(spans) < len(key_parts):
        return None
    if [spans[i].group(0).casefold() for i in range(len(key_parts))] != [part.casefold() for part in key_parts]:
        return None
    end = spans[len(key_parts) - 1].end()
    remainder = content[end:]
    leading_len = len(remainder) - len(remainder.lstrip())
    leading = remainder[:leading_len]
    value_and_tail = remainder[leading_len:]
    trailing = value_and_tail[len(value_and_tail.rstrip()):]
    current = value_and_tail.strip()
    if current != expected_old:
        raise InpPatchError(f"precondition failed for {key}: expected {expected_old!r}, found {current!r}")
    patched = content[:end] + leading + new_value + trailing + comment
    return patched.encode("latin-1") + ending, current


def _time_seconds(text: str) -> int | None:
    value = text.strip()
    # Fixed EPANET input2.c::hour returns bare decimal values in hours;
    # input3.c::timedata multiplies them by 3600. Never interpret them as
    # seconds or truncate fractional seconds when constructing exact patches.
    decimal = re.fullmatch(r"(\d+(?:\.\d+)?)(?:\s+(seconds?|sec|minutes?|min|hours?|hr|days?))?", value, flags=re.IGNORECASE)
    if decimal:
        unit = (decimal.group(2) or "hours").lower()
        multiplier = 1 if unit.startswith("sec") else 60 if unit.startswith("min") else 86400 if unit.startswith("day") else 3600
        seconds = Fraction(decimal.group(1)) * multiplier
        return int(seconds) if seconds.denominator == 1 else None
    parts = value.split(":")
    if len(parts) not in (2, 3) or any(not part.isdigit() for part in parts):
        return None
    if len(parts) == 2:
        hours, minutes = map(int, parts)
        seconds = 0
    else:
        hours, minutes, seconds = map(int, parts)
    if minutes >= 60 or seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _format_time_seconds(seconds: float) -> str:
    whole = int(seconds)
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    if secs:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}"
