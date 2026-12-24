import sys

VERSION = "1.23.7"
REPOSITORY = "Wolklaw/Androidbox"

if sys.platform == "win32":
    # Windows only fetches a root certificate when something asks it to check one, and Python's own check never
    # does. On a new PC that failed every download with CERTIFICATE_VERIFY_FAILED, so let Windows do the checking
    import truststore

    truststore.inject_into_ssl()
