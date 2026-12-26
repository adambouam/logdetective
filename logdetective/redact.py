"""Hide secrets and personal data. Best effort: it knows common shapes, not every secret."""

from __future__ import annotations

import ipaddress
import re

SECRET, EMAIL, IP = "<SECRET>", "<EMAIL>", "<IP>"

# No boundary on the left: any prefix may precede these words, however long.
_KEY = (r"(?:pass(?:w(?:or)?ds?|code|phrase)?|pwd|secrets?(?:[_-]?key)?|token|credentials?"
        r"|(?:api|access|account|private|ssh|signing|encryption|shared|storage|master)[_-]?key"
        r"(?:[_-]?id)?|authorization|cookie|session[_-]?(?:id|key)|signature|jwt|csrf"
        r"|(?<![A-Za-z])(?:o?auth|sig|otp|pin))"
        r"(?:[_-]?(?:hash|value|old|new|confirm(?:ation)?|\d{1,2}))?")
# An unquoted value runs to the next space. Punctuation ends it only where another field,
# a closing bracket or the end of the text follows: "password=a,b" is one value.
_BARE = (r"(?:[^\s\"'`,;&)\]}\\]|\\(?![\"'])|[\"'](?=\w)"
         r"|[,;&)\]}](?![\s,;&)\]}\"'`\\]|$|[\w.-]{1,40}\s?[=:]))+")
_KEY_VALUE = re.compile(
    r"(" + _KEY + r"(?:\\*[\"'])?\s{0,20}(?:=>|->|:=|=|:(?!:)|%3[AD])\s{0,20})"
    r"(\\+\"(?:(?!\\+\").)*(?:\\+\"|$)|\"(?:[^\"\\]|\\.)*(?:\"|\\?$)|'(?:[^'\\]|\\.|'')*(?:'|\\?$)"
    r"|\[[^\]\n]*(?:\]|(?=\n)|$)|\{[^}\n]*(?:\}|(?=\n)|$)"
    r"|(?:Bearer|Basic|Digest|Token)\s+[^\s\"',;`]+|" + _BARE + ")", re.I)
_XML = re.compile(r"(<[\w:.-]{0,60}?" + _KEY + r"(?:\s[^<>]{0,200})?>)([^<]+)", re.I)
_FOR_SOMEONE = re.compile(r"\b((?:password|passphrase|passcode|secret|token|pin) (?:for|of) \S{1,100}"
                          r"\s*[:=]\s*)(\S+)", re.I)
_HEADER = re.compile(r"\b((?:set-)?cookie|(?:proxy-)?authorization)(\s*:\s*)([^\"'\r\n]+)", re.I)
_SPOKEN = re.compile(r"\b(password|passphrase|passwd|secret|api key|token)(\s+(?:is|was)\s+|\s+[\"'])"
                     r"([^\s\"']+)", re.I)
_BEARER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", re.I)
_FLAG = re.compile(r"(--?(?:password|passwd|pass|token|secret|api-key)\s+)(\S+)", re.I)
# Passwords in the arguments of common programs: curl -u me:x, mysql -px, sshpass -p x, redis-cli -a x.
_LOGIN = re.compile(r"((?:^|\s)(?:-u|--user|--proxy-user)[\s=]{0,5}[\"']?[^\s:\"']{1,100}:)([^\s\"']+)")
_ARGUMENT = re.compile(r"(\b(?:mysql\w{0,20}|mariadb[\w-]{0,20})\s(?:[^|;&\n]{0,300}?\s)?-p|\bsshpass\s+-p\s*"
                       r"|\bredis-cli\s(?:[^|;&\n]{0,300}?\s)?-a\s+)(\S+)")
# The password may itself contain "@" or "/", so it runs to the last "@" of the word. A plain
# port number followed by a path is not a password. JSON may escape slashes as "\\/".
_URL_LOGIN = re.compile(r"(:\\?/\\?/)[^\s/@:\"']{0,200}:"
                        r"(?:(?!\d{1,5}[/?#\\])[^\s\"'<>]{1,300}@|(?!\d{1,5}$)[^\s/@\"']{1,300}$)")
_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
                        re.S)
_KNOWN = re.compile(
    r"\beyJ[\w-]{8,}(?:\.[\w-]*){0,2}"  # JWT
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{12,}"  # AWS
    r"|\bgh[pousr]_[A-Za-z0-9]{16,}|\bgithub_pat_\w{16,}|\bglpat-[\w-]{12,}"
    r"|\bxox[a-z]-[\w-]{8,}|\b(?:sk|pk|rk)[-_](?:live|test|ant|proj)[-_][\w-]{8,}|\bsk-[\w-]{20,}"
    r"|\bAIza[\w-]{20,}|\bnpm_[A-Za-z0-9]{20,}|\bya29\.[\w-]{10,}")
# Plain substring checks on lower-cased text decide whether the slower patterns are worth
# running. They must cover everything the patterns above can match.
_HINTS = ("pass", "pwd", "secret", "token", "key", "auth", "cookie", "credential", "session",
          "sig", "jwt", "csrf", "otp", "pin", "bearer", "basic", "://", ":\\/", "eyj", "akia",
          "asia", "ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat", "glpat", "xox", "sk-",
          "sk_", "pk-", "pk_", "rk-", "rk_", "aiza", "npm_", "ya29", "-u", "mysql", "mariadb", "redis-cli")

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}(?:@|%40|\\u0040)[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\d|\.\d)")
_IPV6 = re.compile(r"(?<![\w:.])(?=[0-9A-Fa-f]{0,4}:)[0-9A-Fa-f:]{3,39}(?:\.\d+){0,3}(?![\w:])")


def _ipv6(match: re.Match) -> str:
    text = match[0]
    # "a::b" is a legal address but far more often a name in C++ or Rust.
    if text.count(":") < 2 or not any(map(str.isdigit, text)):
        return text
    try:
        ipaddress.IPv6Address(text)
        return IP
    except ValueError:
        try:  # "fe80::1:" at the end of a clause
            ipaddress.IPv6Address(text[:-1])
            return IP + text[-1]
        except ValueError:
            return text


def redact_ips(text: str) -> str:
    if text.count(".") >= 3:
        text = _IPV4.sub(IP, text)
    if text.count(":") >= 2:
        text = _IPV6.sub(_ipv6, text)
    return text


def redact_emails(text: str) -> str:
    return _EMAIL.sub(EMAIL, text) if "@" in text or "%40" in text or "u0040" in text else text


def redact_secrets(text: str) -> str:
    """Hide passwords, tokens and keys, but leave e-mail and IP addresses."""
    lowered = text.lower()
    for hint in _HINTS:
        if hint in lowered:
            break
    else:
        return text
    text = _KEY_BLOCK.sub(SECRET, text)
    text = _URL_LOGIN.sub(lambda m: m[1] + SECRET + ("@" if m[0][-1] == "@" else ""), text)
    text = _KNOWN.sub(SECRET, text)
    text = _HEADER.sub(rf"\1\2{SECRET}", text)
    text = _FOR_SOMEONE.sub(rf"\1{SECRET}", text)
    text = _KEY_VALUE.sub(_key_value, text)
    if "</" in text:
        text = _XML.sub(rf"\1{SECRET}", text)
    text = _BEARER.sub(rf"\1 {SECRET}", text)
    text = _FLAG.sub(rf"\1{SECRET}", text)
    text = _ARGUMENT.sub(rf"\1{SECRET}", _LOGIN.sub(rf"\1{SECRET}", text))
    return _SPOKEN.sub(rf"\1\2{SECRET}", text)


def _key_value(match: re.Match) -> str:
    value = match[2]
    if value[0] in "[{":
        return match[1] + value[0] + SECRET + {"[": "]", "{": "}"}[value[0]]
    quote = re.match(r"\\*[\"']", value)
    if not quote:
        return match[1] + SECRET
    closing = quote[0] if len(value) > len(quote[0]) and value.endswith(quote[0]) else ""
    return match[1] + quote[0] + SECRET + closing


def redact(text: str) -> str:
    """Hide secrets, e-mail addresses and IP addresses."""
    return redact_ips(redact_emails(redact_secrets(text)))


def cut(text: str, limit: int) -> str:
    """Shorten text without leaving half a word at the end: it could be half a secret that
    masking no longer recognises."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(c) for c in " \t\n\"',;(){}[]<>")
    return head[:end + 1].rstrip() + " ..."


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text: str, limit: int = 0) -> str:
    """Make log text safe for a terminal: no escape codes, one line."""
    text = " ".join(_CONTROL.sub("", text).split())
    return text[:limit - 3] + "..." if limit and len(text) > limit else text


def clean_and_mask(lines: list[str]) -> list[str]:
    """Clean each line, then mask them together. Cleaning first joins what spaces or control characters kept
    apart, such as "password" + 30 spaces + "= x", which masking would miss and a later cleaning would join.
    Masking them together recognises a "password:" with its value, or a private key, over several lines."""
    return redact("\n".join(clean(line) for line in lines)).split("\n")
