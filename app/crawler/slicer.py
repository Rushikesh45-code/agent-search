"""Split a Document into heading-aware slices of bounded size."""

import hashlib
import re

from app.crawler.models import Document, Slice

DEFAULT_MAX_CHARS = 1500
DEFAULT_OVERLAP = 150
MIN_MAX_CHARS = 100

HEADING = re.compile(r"^#{1,6}\s+(.*)$")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def create_slices(
    document: Document,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[Slice]:
    """Return slices in reading order; no slice content exceeds `max_chars`.

    `overlap` applies only when one long paragraph has to be cut: the next piece
    repeats up to that many characters of whole sentences.
    """
    if max_chars < MIN_MAX_CHARS:
        raise ValueError(f"max_chars must be at least {MIN_MAX_CHARS}")
    if not 0 <= overlap < max_chars:
        raise ValueError("overlap must be between 0 and max_chars")

    slices: list[Slice] = []
    for heading, blocks in _sections(document.content):
        for kind, content in _pack(blocks, max_chars, overlap):
            position = len(slices)
            key = f"{document.url}\n{position}\n{content}".encode("utf-8", errors="replace")
            slices.append(Slice(
                slice_id=hashlib.sha256(key).hexdigest()[:16],
                document_url=document.url,
                heading=heading,
                content_type=kind,
                content=content,
                position=position,
            ))
    return slices


def _kind(line: str) -> str:
    stripped = line.lstrip()
    if stripped.startswith("|"):
        return "table"
    if re.match(r"([-*+]|\d+[.)])\s", stripped):
        return "list"
    return "text"


def _sections(content: str) -> list[tuple[str | None, list[tuple[str, str]]]]:
    """Group the content into (heading, [(kind, block), ...])."""
    sections: list[tuple[str | None, list[tuple[str, str]]]] = [(None, [])]
    lines: list[str] = []
    kind = "text"
    in_code = False

    def flush():
        block = "\n".join(lines).strip("\n")
        if block.strip():
            sections[-1][1].append((kind, block))
        lines.clear()

    for line in content.splitlines():
        if line.lstrip().startswith("```"):
            if not in_code:
                flush()
                kind = "code"
                lines.append(line)
            else:
                lines.append(line)
                flush()
            in_code = not in_code
        elif in_code:
            lines.append(line)
        elif match := HEADING.match(line):
            flush()
            sections.append((match.group(1).strip(), []))
        elif not line.strip():
            flush()
        else:
            if lines and _kind(line) != kind:
                flush()
            kind = _kind(line)
            lines.append(line)
    flush()
    return sections


def _pack(blocks, max_chars, overlap) -> list[tuple[str, str]]:
    """Join neighbouring blocks of one section until the size limit is reached."""
    packed: list[tuple[str, str]] = []
    for kind, block in blocks:
        for piece in _split(kind, block, max_chars, overlap):
            if packed and len(packed[-1][1]) + len(piece) + 2 <= max_chars:
                previous_kind, previous = packed[-1]
                merged_kind = kind if kind == previous_kind else "mixed"
                packed[-1] = (merged_kind, f"{previous}\n\n{piece}")
            else:
                packed.append((kind, piece))
    return packed


def _split(kind, block, max_chars, overlap) -> list[str]:
    if len(block) <= max_chars:
        return [block]
    if kind == "text":
        units = SENTENCE_END.split(block)
        return _fill(units, " ", max_chars, overlap)
    if kind == "code":
        lines = block.split("\n")
        opening, body = lines[0][:20], lines[1:]
        if body and body[-1].lstrip().startswith("```"):
            body = body[:-1]
        room = max_chars - len(opening) - len("\n\n```")
        return [f"{opening}\n{part}\n```" for part in _fill(body, "\n", room, 0)]
    return _fill(block.split("\n"), "\n", max_chars, 0)


def _fill(units, separator, limit, overlap) -> list[str]:
    """Greedily join units into parts of at most `limit` characters."""
    fitted: list[str] = []
    for unit in units:
        # A single sentence or line longer than the limit is cut at a space.
        while len(unit) > limit:
            cut = unit.rfind(" ", 1, limit + 1)
            cut = cut if cut > 0 else limit
            fitted.append(unit[:cut])
            unit = unit[cut:].lstrip(" ")
        fitted.append(unit)

    parts: list[str] = []
    current: list[str] = []
    for unit in fitted:
        if current and len(separator.join(current + [unit])) > limit:
            parts.append(separator.join(current))
            carried: list[str] = []
            for previous in reversed(current):
                candidate = [previous] + carried
                if (len(separator.join(candidate)) > overlap
                        or len(separator.join(candidate + [unit])) > limit):
                    break
                carried = candidate
            current = carried
        current.append(unit)
    if current:
        parts.append(separator.join(current))
    return [part for part in parts if part.strip()]
