# app/validators/links.py
import ipaddress
import re
from urllib.parse import unquote, urlsplit


def validate_url(url):
    decoded = unquote(url)
    if (
        not url or len(url) > 2048 or "\\" in decoded
        or any(char.isspace() for char in url)
        or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
    ):
        raise ValueError("Enter a valid HTTP or HTTPS address.")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host or parts.username is not None:
            raise ValueError
        if parts.port == 0 or "%" in host:
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            name = host.rstrip(".").encode("idna").decode("ascii")
            if len(name) > 253 or not all(re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label,
            ) for label in name.split(".")):
                raise ValueError
    except (ValueError, UnicodeError) as error:
        raise ValueError("Enter a valid HTTP or HTTPS address.") from error
    return url
