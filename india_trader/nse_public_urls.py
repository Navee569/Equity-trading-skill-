"""Exact public NSE origin aliases; no arbitrary redirect or broker API trust."""
from urllib.parse import urlsplit, parse_qsl

NSE_ARCHIVE_HOSTS = frozenset({"nsearchives.nseindia.com", "nsearchives.nseindia.in"})
NSE_PUBLIC_HOSTS = frozenset({"www.nseindia.com", "www.nseindia.in"}) | NSE_ARCHIVE_HOSTS
WEBSITE_ALIASES = frozenset({"www.nseindia.com", "www.nseindia.in"})


def same_nse_resource(requested, resolved):
    """Permit the verified website alias while retaining resource identity."""
    try:
        first, last = urlsplit(requested), urlsplit(resolved)
        for parsed in (first, last):
            if (parsed.scheme != "https" or parsed.hostname not in NSE_PUBLIC_HOSTS or
                    parsed.username or parsed.password or parsed.port not in (None, 443) or parsed.fragment):
                return False
        same_origin = (first.hostname == last.hostname or
                       first.hostname in WEBSITE_ALIASES and last.hostname in WEBSITE_ALIASES or
                       first.hostname in NSE_ARCHIVE_HOSTS and last.hostname in NSE_ARCHIVE_HOSTS)
        return (same_origin and first.path == last.path and
                sorted(parse_qsl(first.query, keep_blank_values=True)) ==
                sorted(parse_qsl(last.query, keep_blank_values=True)))
    except (ValueError, TypeError, AttributeError):
        return False
