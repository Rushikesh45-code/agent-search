"""A small robots.txt parser with `*` and `$` support (RFC 9309).

urllib.robotparser treats wildcards literally, which would let us fetch pages a
site has disallowed, so matching is done here without regular expressions.
"""

from dataclasses import dataclass, field
from urllib.parse import unquote


@dataclass
class RobotsRules:
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)
    crawl_delay: float | None = None

    def allows(self, path: str) -> bool:
        """Longest matching pattern wins; Allow wins a tie."""
        path = unquote(path) or "/"
        best_length, allowed = -1, True
        for allow, pattern in self.rules:
            if _matches(pattern, path):
                length = len(pattern)
                if length > best_length or (length == best_length and allow):
                    best_length, allowed = length, allow
        return allowed


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    first, *rest = pattern.split("*")
    if not path.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not anchored or position == len(path)
    *middle, last = rest
    for part in middle:
        found = path.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    if anchored:
        return path.endswith(last) and len(path) - len(last) >= position
    return path.find(last, position) >= 0


def parse_robots(text: str, agent: str) -> RobotsRules:
    """Return the rules for `agent`, falling back to the `*` group."""
    agent = agent.lower()
    groups: dict[str, RobotsRules] = {}
    current: list[str] = []
    reading_agents = False

    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if not reading_agents:
                current = []
            current.append(value.lower())
            groups.setdefault(value.lower(), RobotsRules())
            reading_agents = True
            continue
        reading_agents = False
        for name in current:
            group = groups[name]
            if key in ("allow", "disallow") and value:
                group.rules.append((key == "allow", unquote(value)))
            elif key == "crawl-delay":
                try:
                    group.crawl_delay = max(0.0, float(value))
                except ValueError:
                    pass

    return groups.get(agent) or groups.get("*") or RobotsRules()
