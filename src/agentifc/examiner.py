"""Private worker, invoked only by the local gate."""

import base64
import json
import resource
import sys

from .gate import examine


def main():
    limits = [(resource.RLIMIT_CORE, 0), (resource.RLIMIT_CPU, 5)]
    if sys.platform.startswith("linux"):
        limits.append((resource.RLIMIT_AS, 512 * 1024 * 1024))
    for kind, maximum in limits:
        soft, hard = resource.getrlimit(kind)
        ceiling = min(n for n in (maximum, soft, hard) if n != resource.RLIM_INFINITY)
        resource.setrlimit(kind, (ceiling, ceiling))
    request = json.load(sys.stdin.buffer)
    passed = examine(base64.b64decode(request["candidate"], validate=True), request["suite"])
    sys.stdout.buffer.write(b"PASS" if passed else b"FAIL")


if __name__ == "__main__":
    main()
