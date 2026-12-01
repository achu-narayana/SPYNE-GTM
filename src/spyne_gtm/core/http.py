"""One TLS context for every HTTP client in the process.

Loading the system's certificate store takes 0.25 s or more (much longer on a small cloud
instance), and httpx does it again for every new client. Clients here are created per
request, so they share this context instead. It verifies certificates exactly as the
default does.
"""

import ssl
from functools import cache


@cache
def tls() -> ssl.SSLContext:
    return ssl.create_default_context()
