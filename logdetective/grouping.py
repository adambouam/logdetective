"""Group similar messages: mask the variable parts, then cluster (after Drain, He et al. 2017)."""

from __future__ import annotations

import re

from logdetective.redact import cut, redact_emails, redact_ips, redact_secrets

MAX_MESSAGE = 1000  # characters of a message used for grouping
MAX_TOKENS = 60
MAX_PATTERNS = 5000
MAX_CANDIDATES = 100  # clusters compared with one new message, most recently used first
MAX_BRANCHES = 100  # different first words per message length before falling back to a wildcard
SIMILARITY = 0.6
ANY = "<*>"
OVERFLOW = "(other messages: pattern limit reached)"

_URL = re.compile(r"\b[a-z][a-z0-9+.-]{1,15}://[^\s\"'<>)\]]+", re.I)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_TIME = re.compile(r"\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?"
                   r"|\b\d\d:\d\d:\d\d(?:[.,]\d+)?\b")
_PATH = re.compile(r"(?<![\w<>/])/[\w.@%+~:-]+(?:/[\w.@%+~:-]+)+/?(?:\?[^\s\"']*)?")
_WINDOWS_PATH = re.compile(r"\b[A-Za-z]:\\[^\s\"']+")
# An HTTP status says what happened, so it must survive number masking.
_STATUS = re.compile(r"(\b(?:status(?:[_ ]?code)?|http(?:/\d(?:\.\d)?)?|returned|code)\\?[\"']?[=: ]+"
                     r"|\" )([1-5]\d\d)(?![\w.])", re.I)
_WITH_DIGIT = re.compile(r"(?<![A-Za-z_-])[A-Za-z_-]*\d[\w-]*")
_SWITCH = re.compile(r"\d[A-Za-z]|[A-Za-z]\d")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NUMBERS = re.compile(r"<N>(?:[.,]<N>)+")
_HEX = re.compile(r"0[xX][0-9a-fA-F]+|[0-9a-fA-F]{12,}")
_LETTER_HEX = re.compile(r"\b(?:[A-Za-z_]+-)?[a-f]{10,}\b")  # an ID that happens to have no digit
_HIDE = str.maketrans("0123456789", "".join(chr(0xE000 + i) for i in range(10)))
_SHOW = {0xE000 + i: str(i) for i in range(10)}


def _mask_word(match: re.Match) -> str:
    word = match[0]
    # Letters and digits that alternate look like a generated ID; "db-1" or "250ms" do not.
    if len(word) >= 6 and len(_SWITCH.findall(word)) >= 2:
        return "<ID>"
    if not word.isdigit() and _HEX.fullmatch(word):
        return "<ID>"
    return _NUMBER.sub("<N>", word)


def mask(message: str) -> str:
    """Replace secrets, URLs, IDs, addresses, paths and numbers with placeholders."""
    text = redact_secrets(cut(message, MAX_MESSAGE))
    if "://" in text:
        text = _URL.sub("<URL>", text)
    text = redact_emails(text)
    if "/" in text:
        text = _PATH.sub("<PATH>", text)
    if ":\\" in text:
        text = _WINDOWS_PATH.sub("<PATH>", text)
    if not any(map(str.isdigit, text)) and "::" not in text:
        return text
    if text.count("-") >= 4:
        text = _UUID.sub("<UUID>", text)
    if ":" in text:
        text = _TIME.sub("<TIME>", text)
    text = redact_ips(text)
    lowered = text.lower()
    has_status = ("\" " in text or "status" in lowered or "http" in lowered
                  or "code" in lowered or "returned" in lowered)
    if has_status:
        text = _STATUS.sub(lambda m: m[1] + m[2].translate(_HIDE), text)
    text = _LETTER_HEX.sub("<ID>", text)
    text = _WITH_DIGIT.sub(_mask_word, text)
    text = _NUMBERS.sub("<N>", text)
    return text.translate(_SHOW) if has_status else text


class Cluster:
    __slots__ = ("id", "tokens")

    def __init__(self, cluster_id: int, tokens: list[str]):
        self.id = cluster_id
        self.tokens = tokens

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


class Grouper:
    """Assigns each message to a cluster of similar messages.

    Clusters never mix services, levels or word counts: that keeps lookups fast
    and stops "request done" and "request failed" from ending up together.
    """

    def __init__(self, max_patterns: int = MAX_PATTERNS):
        self.max_patterns = max_patterns
        self.clusters: list[Cluster] = []
        self.overflowed = 0
        self._tree: dict[tuple, dict[str, list[Cluster]]] = {}
        self._overflow: dict[tuple, Cluster] = {}
        self._recent: dict[tuple, tuple[Cluster, str, str]] = {}

    def add(self, service: str, level: str, message: str) -> Cluster:
        return self.assign(service, level, message)[0]

    def assign(self, service: str, level: str, message: str) -> tuple[Cluster, str, str]:
        """Return the cluster, the message's own wording without its variable parts, and the
        masked message to show for that wording."""
        masked = mask(message)
        # Most lines repeat a masked text exactly, so remember the answer.
        key = (service, level, masked)
        known = self._recent.get(key)
        if known is None:
            cluster = self._find(service, level, masked)
            wording = " ".join(ANY if "<" in t else t for t in masked.split()[:MAX_TOKENS])
            if len(self._recent) > 20_000:
                self._recent.clear()
            known = self._recent[key] = cluster, wording, " ".join(masked.split()[:MAX_TOKENS])
        if known[0].tokens[0] == OVERFLOW:
            self.overflowed += 1
        return known

    def _find(self, service: str, level: str, masked: str) -> Cluster:
        tokens = masked.split() or ["(empty)"]
        if len(tokens) > MAX_TOKENS:
            tokens = tokens[:MAX_TOKENS] + ["..."]
        branches = self._tree.setdefault((service, level, len(tokens)), {})
        first = ANY if "<" in tokens[0] else tokens[0]
        if first not in branches and len(branches) >= MAX_BRANCHES:
            first = ANY
        candidates = branches.get(first, [])

        best, best_score = None, 0.0
        for cluster in candidates[-MAX_CANDIDATES:]:
            score = _similarity(cluster.tokens, tokens)
            if score > best_score:
                best, best_score = cluster, score
        if best is not None and best_score >= SIMILARITY:
            if candidates[-1] is not best:
                candidates.remove(best)
                candidates.append(best)
            best.tokens = [a if a == b else ANY for a, b in zip(best.tokens, tokens)]
            return best
        if len(self.clusters) >= self.max_patterns:
            return self._other(service, level)
        cluster = Cluster(len(self.clusters), tokens)
        self.clusters.append(cluster)
        branches.setdefault(first, []).append(cluster)
        return cluster

    def _other(self, service: str, level: str) -> Cluster:
        cluster = self._overflow.get((service, level))
        if cluster is None:
            cluster = Cluster(len(self.clusters), [OVERFLOW])
            self.clusters.append(cluster)
            self._overflow[(service, level)] = cluster
        return cluster


def _similarity(known: list[str], new: list[str]) -> float:
    """Share of equal words. A wildcard counts a little, so specific clusters win ties."""
    same = 0.0
    for a, b in zip(known, new):
        if a == b:
            same += 1
        elif a == ANY or ("<" in a and "<" in b):
            same += 0.4
    return same / len(known)
