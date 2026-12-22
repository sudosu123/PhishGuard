"""Deterministic URL checks for PhishGuard (Python standard library only).

This is NOT a live website scanner. It only inspects the URL text that the user
pasted and reports objective red flags (shorteners, punycode, IP hosts, brand
lookalikes, etc.). The LLM uses these findings as extra context.
"""

from __future__ import annotations

import difflib
import ipaddress
import re
import unicodedata
from urllib.parse import urlparse

# Matches http(s)://... or www.... in pasted text.
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'`()\[\]{}]+", re.IGNORECASE)

# Also catches bare domains pasted without a scheme (e.g. paypal.verify.example.com/login).
_BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9@._/-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?::\d+)?(?:/[^\s<>\"'`()\[\]{}]*)?",
    re.IGNORECASE,
)

# Common file extensions that look like "domain.tld" but are not websites.
_FILE_EXTS = {
    "js", "ts", "jsx", "tsx", "py", "md", "txt", "json", "html", "css",
    "zip", "pdf", "png", "jpg", "jpeg", "gif", "svg", "exe", "dll",
    "env", "csv", "xml", "yaml", "yml", "sh", "bat", "ps1", "log",
    "db", "sqlite", "tmp", "mp4", "mp3", "doc", "docx", "xls", "xlsx",
}

# Well-known URL shortening services (a scammer can hide the real destination).
_SHORTENERS = {
    "bit.ly", "bitly.com", "tinyurl.com", "t.co", "goo.gl", "ow.ly",
    "is.gd", "buff.ly", "cutt.ly", "rebrand.ly", "shorturl.at", "rb.gy",
    "tiny.cc", "lnkd.in", "s.id", "v.gd", "clck.ru",
}

# Small built-in brand list used for typosquatting / impersonation checks.
_BRANDS = {
    "paypal", "google", "microsoft", "amazon", "apple", "instagram",
    "facebook", "whatsapp", "netflix", "linkedin", "yahoo", "outlook",
    "office365", "dropbox", "chase", "bankofamerica", "wellsfargo",
    "hsbc", "barclays", "icici", "hdfc", "sbi", "coinbase", "binance",
    "dhl", "fedex", "ups", "usps", "flipkart", "zomato", "swiggy",
}

# Official registrable domains for the brands above (to avoid false positives).
_OFFICIAL_DOMAINS = {
    "paypal.com", "google.com", "googleapis.com", "google.co.in",
    "microsoft.com", "microsoftonline.com", "live.com", "outlook.com",
    "office.com", "amazon.com", "amazon.in", "amazonaws.com", "apple.com",
    "icloud.com", "instagram.com", "facebook.com", "fb.com", "whatsapp.com",
    "netflix.com", "linkedin.com", "yahoo.com", "dropbox.com",
    "chase.com", "bankofamerica.com", "wellsfargo.com", "hsbc.com",
    "barclays.co.uk", "icicibank.com", "hdfcbank.com", "sbi.co.in",
    "coinbase.com", "binance.com", "dhl.com", "fedex.com", "ups.com",
    "usps.com", "flipkart.com", "zomato.com", "swiggy.com",
}

# Common two-part public suffixes (kept small on purpose for beginners).
_MULTI_SUFFIXES = {
    "co.uk", "org.uk", "com.au", "co.in", "org.in", "net.in", "co.nz",
    "com.br", "co.jp", "com.sg", "co.za", "com.mx",
}

# Words that suggest a login / credential / payment page.
_CREDENTIAL_WORDS = (
    "login", "signin", "sign-in", "log-in", "verify", "verification",
    "account", "password", "passwd", "otp", "confirm", "secure",
    "billing", "payment", "wallet", "banking", "update",
)

# Sentence punctuation that often follows a URL in pasted text.
_TRIM_TRAILING = ".,;:!?)]}»”'"


def _clean_url(raw: str) -> str:
    """Trim trailing sentence punctuation that is not part of a URL."""
    url = raw.rstrip(_TRIM_TRAILING)
    if url.startswith("www."):
        url = "https://" + url
    return url


def _registrable_domain(host: str) -> str:
    """Approximate the registrable domain (e.g. secure.paypal.com -> paypal.com)."""
    labels = [label for label in host.split(".") if label]
    if len(labels) < 2:
        return host
    last_two = ".".join(labels[-2:])
    if len(labels) >= 3 and last_two in _MULTI_SUFFIXES:
        return ".".join(labels[-3:])
    return last_two


def _deobfuscate(label: str) -> str:
    """Normalize simple leetspeak / lookalike substitutions in a domain label."""
    return (
        label.replace("0", "o")
        .replace("1", "l")
        .replace("3", "e")
        .replace("5", "s")
        .replace("8", "b")
        .replace("rn", "m")
    )


def _check_brand_flags(host: str, flags: list[str], details: list[str]) -> None:
    """Check for brand impersonation, typosquatting, and subdomain tricks."""
    registrable = _registrable_domain(host)
    if registrable in _OFFICIAL_DOMAINS:
        return  # Looks like a known official domain; skip brand suspicion.

    brand_part = registrable.split(".")[0]
    deobfuscated = _deobfuscate(brand_part)

    # Exact brand as the registrable name on a non-official suffix (e.g. paypal-login.net)
    # or a brand name embedded in the domain (e.g. micros0ft-secure.com).
    for brand in _BRANDS:
        if brand_part == brand:
            continue
        close = difflib.get_close_matches(brand_part, [brand], n=1, cutoff=0.82)
        if close and len(brand_part) >= 4:
            flags.append("Typosquatting / brand lookalike")
            details.append(f"Domain '{brand_part}' closely resembles '{brand}'")
            break
        if len(brand) >= 5 and brand in deobfuscated:
            flags.append("Brand impersonation in domain")
            details.append(f"Domain contains brand-like text '{brand}' but is not an official domain")
            break

    # Brand used as a subdomain of an unrelated site (e.g. paypal.verify.example.com
    # or micros0ft-secure-login.example.co).
    subdomain = host[: -(len(registrable) + 1)].strip(".") if host.endswith(registrable) else ""
    if subdomain:
        deobfuscated_sub = _deobfuscate(subdomain)
        for brand in _BRANDS:
            if brand in deobfuscated_sub and brand != brand_part:
                flags.append("Brand name in suspicious subdomain")
                details.append(f"'{brand}' appears in a subdomain of '{registrable}'")
                break


def inspect_url(url: str) -> dict[str, object]:
    """Inspect a single URL and return {url, flags, note}."""
    flags: list[str] = []
    details: list[str] = []

    try:
        parsed = urlparse(url)
    except ValueError:
        return {"url": url, "flags": ["Malformed URL"], "note": "Could not parse this URL."}

    host = (parsed.hostname or "").lower().rstrip(".")
    scheme = (parsed.scheme or "").lower()
    path_and_host = f"{host}{parsed.path}{parsed.query}".lower()

    if not host:
        return {"url": url, "flags": ["Malformed URL"], "note": "No hostname found in this URL."}

    # 1) URL shortener (hides the actual destination).
    if host in _SHORTENERS or any(host.endswith("." + s) for s in _SHORTENERS):
        flags.append("URL shortener")
        details.append(f"'{host}' hides the real destination")

    # 2) IP-literal host (legitimate sites rarely link directly to an IP).
    try:
        ipaddress.ip_address(host)
        flags.append("IP address instead of domain")
        details.append("Uses a raw IP address rather than a named domain")
    except ValueError:
        pass  # Normal domain name.

    # 3) Punycode or non-ASCII / homograph characters.
    if any(ord(ch) > 127 for ch in host) or any(label.startswith("xn--") for label in host.split(".")):
        flags.append("Punycode / lookalike characters")
        details.append("Host contains non-ASCII or punycode characters that can disguise a domain")

    # 4) Insecure HTTP on a credential/payment-looking link.
    if scheme == "http" and any(word in path_and_host for word in _CREDENTIAL_WORDS):
        flags.append("Insecure HTTP on sensitive page")
        details.append("Uses http:// (not encrypted) for a login/verification/payment-looking link")

    # 5) Brand impersonation / typosquatting / subdomain tricks.
    _check_brand_flags(host, flags, details)

    # Deduplicate while preserving order.
    seen: set[str] = set()
    flags = [f for f in flags if not (f in seen or seen.add(f))]
    seen_details: set[str] = set()
    details = [d for d in details if not (d in seen_details or seen_details.add(d))]

    note = "; ".join(details) if details else "No obvious red flags in the URL text (not a live safety check)."
    return {"url": url, "flags": flags, "note": note}


def inspect_urls(text: str, *, max_urls: int = 10) -> list[dict[str, object]]:
    """Extract and inspect URLs from a message. Returns a list of findings."""
    if not text:
        return []

    # Collect URLs with an explicit scheme first, then bare domains.
    raw_urls = [_clean_url(m.group(0)) for m in _URL_RE.finditer(text)]
    covered = [m.span() for m in _URL_RE.finditer(text)]

    for match in _BARE_DOMAIN_RE.finditer(text):
        start, end = match.span()
        if any(start >= cs and end <= ce for cs, ce in covered):
            continue  # Already captured by _URL_RE.
        bare = match.group(0).rstrip(_TRIM_TRAILING)
        tld = bare.split("://")[-1].split("/")[0].split(":")[0].rsplit(".", 1)[-1].lower()
        if tld in _FILE_EXTS:
            continue
        raw_urls.append("https://" + bare)

    findings: list[dict[str, object]] = []
    seen: set[str] = set()
    for url in raw_urls:
        if url in seen:
            continue
        seen.add(url)
        findings.append(inspect_url(url))
        if len(findings) >= max_urls:
            break
    return findings


def format_findings_for_llm(findings: list[dict[str, object]]) -> str:
    """Create a short, clearly labeled context block to append to the LLM input."""
    if not findings:
        return ""
    lines = [
        "[Automated Link Inspection — deterministic text checks only; not a live website scan]",
    ]
    for item in findings:
        url = str(item.get("url", ""))
        flags = item.get("flags") or []
        note = str(item.get("note", ""))
        flag_text = ", ".join(flags) if flags else "no obvious text-level red flags"
        lines.append(f"- {url} -> {flag_text}. {note}")
    lines.append("Use these objective signals to support your analysis, but do not claim they prove a site is safe or unsafe.")
    return "\n".join(lines)
