"""Validation of the public links that support statements about parts."""

from urllib.parse import urlsplit

SOURCE_URL_LIMIT = 1024


def source_url(value: str) -> str:
    try:
        url = urlsplit(value)
        _ = url.port
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or not value.isprintable()
                or any(c.isspace() or c in '<>"`\\' for c in value)):
            raise ValueError("invalid URL")
    except ValueError as exc:
        raise ValueError("source must be an HTTPS datasheet or catalog URL with a host") from exc
    return value
