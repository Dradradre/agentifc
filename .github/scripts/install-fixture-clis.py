"""Install pinned native CLIs into an empty CI directory for offline transport tests."""

from __future__ import annotations

import base64
import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

# Digests are the publishers' npm dist.integrity SHA-512 values, pinned at review time.
CHECKSUMS = {
    "darwin-arm64": (
        "x9yT07lVYrIe9GiqwIkrgJt/vXkDVFz4VljRAQsAmhNQTdr+egTzUMbM6kGtTl0VN9TjEBdeBTWimSWNlkkHcg==",
        "hIYTkRUpuYpkVfTq4cpby0PXqhAVcIgE7f6FoyY1lt2RyARj3GXS1Can/dIYUBItVhXzhb98HYHZNzCX74QRlQ==",
    ),
    "darwin-x64": (
        "EZLW++xdIyxFpVRxhHgg2TC3u8BMdEc/Zg2zm0eRZnfC9znzr7sobDgQsb8r4vw209E5rcfpbt1V5Nrmeg9E9w==",
        "pwN5uNEKx/mZjwBEf/6CKq6SJMfJS5kruV3sJQAk7ebIPvC58Ote3CicIxETDZtjLj35rNv3PLPd7mHCg6hGPw==",
    ),
    "linux-arm64": (
        "7Bq+2p46Utor4m4T5f+RLdmTSjP6I/isQYQTGqVDJKAuhDE6dxEBFw/0yzO/PGqcmYRi45mJeN/Ln1XQqHFhcg==",
        "9z17t4bbUJ9UCIb49O4PoA+ki+45q3rd8nZ8PeH6sYnlKkBld/Xpo/OS3h3Ti954+foshX4o7k5TCU8N7zzqQA==",
    ),
    "linux-x64": (
        "cUAH9W7KrcfM5v7hWjvv1rurvAAgvOe+BVfOlk17sXH3Vqh9V+tVj0WZin6RiJ8MiZ7RpEtVfaVKPcgrY3x6Vw==",
        "l66NZkQgdk2C3pbcfULDz42yEUB581MVA6I+Y43Wp4OIqEy73HCdmZ0GTjeAHY2ycuH4N00d9VsLrwT1jxshTw==",
    ),
}


def install(directory, name, archive, expected):
    with tempfile.TemporaryFile() as download:
        digest = hashlib.sha512()
        with urllib.request.urlopen("https://registry.npmjs.org/" + archive, timeout=45) as response:
            while chunk := response.read(1024 * 1024):
                download.write(chunk)
                digest.update(chunk)
        if digest.digest() != base64.b64decode(expected, validate=True):
            raise ValueError(f"{name} package digest mismatch")
        download.seek(0)
        with tarfile.open(fileobj=download, mode="r:gz") as package:
            matches = [m for m in package if m.isfile() and Path(m.name).name == name]
            if len(matches) != 1:
                raise ValueError(f"expected one native {name} binary")
            with package.extractfile(matches[0]) as binary, (directory / name).open("xb") as target:
                shutil.copyfileobj(binary, target)
                os.fchmod(target.fileno(), 0o755)


def main(directory):
    directory.mkdir(mode=0o700, exist_ok=False)
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64"}[platform.machine()]
    target = platform.system().lower() + "-" + arch
    claude, codex = CHECKSUMS[target]
    name = "claude-code-" + target
    install(directory, "claude", f"@anthropic-ai/{name}/-/{name}-2.1.323.tgz", claude)
    install(directory, "codex", f"@openai/codex/-/codex-0.171.0-{target}.tgz", codex)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
