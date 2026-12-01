"""Kernel isolation for a disposable checkout. No host home or inherited credentials."""

from __future__ import annotations

import asyncio
import json
import math
import os
import platform
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from functools import cache
from pathlib import Path

from .store import MAX_FILE, Denied


def relative(name):
    parts = name.split("/")
    if (
        len(name) > 512
        or "\\" in name
        or any(
            not p or p in (".", "..") or p.casefold() == ".git" or any(ord(c) < 32 for c in p)
            for p in parts
        )
    ):
        raise Denied("invalid artifact path")
    return Path(*parts)


def read_output(root, name):
    """Use openat per component; neither symlinks nor devices become exported files."""
    parts = relative(name).parts
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = nxt
        child = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(child, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX_FILE:
                raise Denied("output must be a bounded regular file")
            data = stream.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise Denied("output exceeded size limit")
            return data
    finally:
        os.close(fd)


class Cell:
    def __init__(self, protected=None):
        self.protected = protected
        self.temp = tempfile.TemporaryDirectory(prefix="ifc-cell-")
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work"
        self.home = self.root / "home"
        self.tmp = self.root / "tmp"
        for p in (self.work, self.home, self.tmp):
            p.mkdir(mode=0o700)
        self.sock = None

    def close(self):
        self.temp.cleanup()

    def put(self, name, data):
        parts = relative(name).parts
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(self.work, flags)
        try:
            for component in parts[:-1]:
                try:
                    os.mkdir(component, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(
                parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
            )
            with os.fdopen(fd, "wb") as target:
                target.write(data)
        finally:
            os.close(parent)

    def env(self):
        toolchain = apple_toolchain()
        tools = {"PATH": "/usr/bin:/bin"}
        if toolchain:
            tools = {
                "DEVELOPER_DIR": str(toolchain),
                "xcrun_nocache": "1",
                "PATH": str(toolchain / "usr" / "bin") + ":/usr/bin:/bin",
            }
            sdk = apple_sdk(toolchain)
            if sdk is not None:
                tools["SDKROOT"] = str(sdk)
        return {
            "HOME": str(self.home),
            "TMPDIR": str(self.tmp),
            **tools,
            "LANG": "C",
            "LC_ALL": "C",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "AgentIFC",
            "GIT_AUTHOR_EMAIL": "cell@example.invalid",
            "GIT_COMMITTER_NAME": "AgentIFC",
            "GIT_COMMITTER_EMAIL": "cell@example.invalid",
        }

    def command(self, argv, *, port=None):
        executable = git_exe() if argv[0] == "/usr/bin/git" else argv[0]
        exe = Path(executable).resolve(strict=True)
        if self.protected is not None and exe.is_relative_to(self.protected):
            raise Denied("cell entry point cannot reside in the private vault")
        if not exe.is_file():
            raise Denied("entry point must be an executable file")
        if platform.system() == "Darwin":

            def q(p):
                return json.dumps(str(p), ensure_ascii=False)

            profile = f"""(version 1)(deny default)(import "system.sb")
              (deny file-read* file-map-executable (subpath "/System/Volumes/Data"))
              (deny network*)(deny mach-lookup)(deny file-write* (subpath "/cores"))
              (allow process-fork)(allow process-exec)
              (deny syscall-unix (syscall-number SYS_setsid SYS_setpgid))
              (deny sysctl-read)
              (allow sysctl-read (sysctl-name-prefix "hw.")
                (sysctl-name "kern.ostype" "kern.osrelease" "kern.osversion" "kern.osproductversion"
                  "kern.argmax" "kern.maxfilesperproc" "vm.pagesize" "sysctl.proc_translated"))
              (allow signal (target same-sandbox))
              (allow file-read* file-map-executable
                (subpath "/bin")(subpath "/usr/bin")(subpath "/usr/libexec")
                (subpath "/Library/Developer/CommandLineTools/usr")
                (literal {q(exe)})(subpath {q(self.root)}))
              (allow file-read* (literal "/dev/fd/0"))
              (allow file-read* (literal "/private/var/select/sh")(literal "/private/var/select/developer_dir")
                (literal "/private/var/db/xcode_select_link"))
              (allow file-read-metadata (literal "/private/var/select")(literal "/Library/Developer/CommandLineTools")
                (literal "/Library/Developer")(literal "/var/db/xcode_select_link"))
              (allow file-read-metadata (path-ancestors {q(self.root)}) (path-ancestors {q(exe)}))
              (allow file-write* (subpath {q(self.root)}))"""
            if toolchain := apple_toolchain():
                profile += f"(allow file-read* file-test-existence (literal {q(toolchain)}))"
                profile += f"(allow file-read* file-map-executable (subpath {q(toolchain / 'usr')}))"
                if sdk := apple_sdk(toolchain):
                    profile += f"(allow file-read* (subpath {q(sdk)}))"
                    profile += f"(allow file-read-metadata file-test-existence (path-ancestors {q(sdk)}))"
                profile += f"(allow file-read-metadata file-test-existence (path-ancestors {q(toolchain)}))"
            if self.protected is not None:
                profile += (
                    f"(deny file-read* file-write* file-map-executable (subpath {q(self.protected)}))"
                )
            if port:
                profile += f'(allow network-outbound (remote ip "localhost:{int(port)}"))'
            return ["/usr/bin/sandbox-exec", "-p", profile, str(exe), *argv[1:]]
        if platform.system() == "Linux":
            bwrap = shutil.which("bwrap")
            if not bwrap:
                raise Denied("Linux requires bubblewrap and user namespaces")
            cmd = [
                bwrap,
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--cap-drop",
                "ALL",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--tmpfs",
                "/tmp",
            ]
            roots = []
            for tree in (
                "/usr/bin",
                "/usr/sbin",
                "/usr/lib",
                "/usr/lib64",
                "/usr/libexec",
                "/usr/include",
                "/etc/alternatives",
                "/usr/share",
                "/bin",
                "/sbin",
                "/lib",
                "/lib64",
            ):
                host = Path(tree)
                if host.is_symlink():
                    cmd += ["--symlink", os.readlink(host), tree]
                elif host.is_dir():
                    cmd += ["--ro-bind", tree, tree]
                    roots.append(host)
            if Path("/etc/ld.so.cache").is_file():
                cmd += ["--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache"]
            if self.protected is not None and any(self.protected.is_relative_to(root) for root in roots):
                cmd += ["--tmpfs", str(self.protected)]
            if not any(exe.is_relative_to(root) for root in roots):
                cmd += ["--ro-bind", str(exe), str(exe)]
            cmd += ["--bind", str(self.root), str(self.root), "--chdir", str(self.work)]
            if port:
                if self.sock is None:
                    raise Denied("missing isolated model relay")
                relay = Path(__file__).with_name("relay.py")
                cmd += [
                    "--ro-bind",
                    str(self.sock),
                    "/run/agentifc.sock",
                    "--ro-bind",
                    str(relay),
                    "/run/ifc-relay.py",
                    "--",
                    "/usr/bin/python3",
                    "-I",
                    "/run/ifc-relay.py",
                    str(port),
                    str(exe),
                    *argv[1:],
                ]
            else:
                cmd += ["--", str(exe), *argv[1:]]
            return cmd
        raise Denied("supported isolation backends are macOS Seatbelt and Linux bubblewrap")

    async def execute(self, argv, **kwargs):
        """Wait for process cleanup before custody of the checkout returns to the caller."""
        stop = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(self.run, argv, cancel=stop, **kwargs))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            stop.set()
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not worker.cancelled():
                worker.exception()
            raise

    def run(self, argv, *, env=None, port=None, timeout=60, cancel=None):
        if not math.isfinite(timeout) or timeout <= 0:
            raise Denied("cell time limit must be positive and finite")
        deadline = time.monotonic() + timeout

        def wait_interval():
            remaining = deadline - time.monotonic()
            if cancel is not None and cancel.is_set():
                raise Denied("cell cancelled")
            if remaining <= 0:
                raise Denied("cell reached its time limit")
            return min(remaining, 0.1) if cancel is not None else remaining

        command = self.command(argv, port=port)
        owner_read = owner_write = None
        if platform.system() == "Darwin":
            owner_read, owner_write = os.pipe()
            command = [
                sys.executable,
                "-I",
                "-S",
                str(Path(__file__).with_name("supervisor.py")),
                str(owner_read),
                *command,
            ]
        try:
            proc = subprocess.Popen(
                command,
                env=self.env() | (env or {}),
                cwd=self.work,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(owner_read,) if owner_read is not None else (),
                start_new_session=True,
            )
        except BaseException:
            if owner_write is not None:
                os.close(owner_write)
            raise
        finally:
            if owner_read is not None:
                os.close(owner_read)
        try:
            chunks = [bytearray(), bytearray()]
            size = 0
            with selectors.DefaultSelector() as streams:
                for index, stream in enumerate((proc.stdout, proc.stderr)):
                    streams.register(stream, selectors.EVENT_READ, index)
                while streams.get_map():
                    for key, _ in streams.select(wait_interval()):
                        block = os.read(key.fd, 65536)
                        if not block:
                            streams.unregister(key.fileobj)
                            continue
                        size += len(block)
                        if size > MAX_FILE:
                            raise Denied("cell transcript exceeded the artifact limit")
                        chunks[key.data].extend(block)
            while proc.poll() is None:
                try:
                    proc.wait(timeout=wait_interval())
                except subprocess.TimeoutExpired:
                    continue
            return subprocess.CompletedProcess(argv, proc.returncode, bytes(chunks[0]), bytes(chunks[1]))
        finally:
            if owner_write is not None:
                os.close(owner_write)
            else:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()


@cache
def apple_toolchain():
    if platform.system() != "Darwin":
        return None
    for path in (
        "/Library/Developer/CommandLineTools",
        "/private/var/select/developer_dir",
        "/var/db/xcode_select_link",
        "/Applications/Xcode.app/Contents/Developer",
    ):
        root = Path(path).resolve()
        if (root / "usr/bin/git").is_file():
            return root
    return None


@cache
def apple_sdk(toolchain):
    for entry in ("SDKs/MacOSX.sdk", "Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk"):
        path = toolchain / entry
        if path.is_dir():
            return path.resolve()
    return None


def git_exe():
    root = apple_toolchain()
    return str(root / "usr/bin/git") if root else "/usr/bin/git"
