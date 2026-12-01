"""Run unchanged coding CLIs in a projected Git worktree and capture labelled outputs."""

from __future__ import annotations

import os
import shutil

from .gateway import Gateway
from .isolate import Cell, git_exe, read_output, relative
from .store import Denied, Label


class PrivateModelInput(Denied):
    """A session with a private ancestor cannot call a public provider."""


def agent_command(provider, cell, gateway, model, prompt):
    exe = shutil.which(provider)
    if not exe:
        raise Denied(f"{provider} executable not installed")
    url = f"http://127.0.0.1:{gateway.port}"
    (cell.home / ".codex").mkdir(exist_ok=True)
    if provider == "claude":
        return (
            [
                exe,
                "-p",
                "--bare",
                "--no-session-persistence",
                "--setting-sources",
                "",
                "--strict-mcp-config",
                "--mcp-config",
                '{"mcpServers":{}}',
                "--disable-slash-commands",
                "--tools",
                "Read,Write,Edit,Bash",
                "--permission-mode",
                "bypassPermissions",
                "--model",
                model,
                "--output-format",
                "json",
                "--",
                prompt,
            ],
            {
                "ANTHROPIC_BASE_URL": url,
                "ANTHROPIC_API_KEY": gateway.token,
                "CLAUDE_CODE_TMPDIR": str(cell.tmp),
                "CLAUDE_TMPDIR": str(cell.tmp),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1",
                "CLAUDE_CONFIG_DIR": str(cell.home / ".claude"),
                "SHELL": "/bin/bash",
            },
        )
    return (
        [
            exe,
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "-s",
            "danger-full-access",
            "--json",
            "--color",
            "never",
            "-m",
            model,
            "-c",
            'model_provider="agentifc"',
            "-c",
            'model_providers.agentifc.name="AgentIFC"',
            "-c",
            f'model_providers.agentifc.base_url="{url}/v1"',
            "-c",
            'model_providers.agentifc.env_key="IFC_SESSION_TOKEN"',
            "-c",
            'model_providers.agentifc.wire_api="responses"',
            "-c",
            'web_search="disabled"',
            "--",
            prompt,
        ],
        {
            "CODEX_HOME": str(cell.home / ".codex"),
            "IFC_SESSION_TOKEN": gateway.token,
            "SHELL": "/bin/bash",
            "RUST_LOG": "error",
        },
    )


async def run(
    store,
    session,
    inputs,
    outputs,
    *,
    command=None,
    provider=None,
    model=None,
    prompt="",
    prompt_version=None,
    fixture=None,
    history=None,
    save_history=False,
    workspace=None,
    timeout=120,
):
    if (command is None) == (provider is None):
        raise Denied("select exactly one command or model")
    if provider and provider not in {"claude", "codex"}:
        raise Denied("unknown provider")
    if len(outputs) != len(set(outputs)) or "@history" in outputs:
        raise Denied("output names must be unique and @history is reserved for Git bundles")
    for name in [*inputs, *outputs]:
        relative(name)
    if workspace:
        if history:
            raise Denied("a managed workspace already pins its history")
        history = store.workspace(workspace)
        save_history = True
    sources = list(inputs.values()) + ([history] if history else [])
    if provider:
        if prompt_version is None:
            prompt_version = store.ingest("operator prompt", prompt.encode(), Label())
        sources.append(prompt_version)
    store.observe(session, sources)
    with store.write():
        store._advance(session, "execution", provider or "local", extra=Label(untrusted=True))
    if provider and store.event_label(store.head(session)).secret:
        raise PrivateModelInput("this session has private inputs; use an offline computation")
    if provider:
        prompt = store.public(prompt_version).decode("utf-8")
        if not model:
            raise Denied("a provider model is required")
        key = os.environ.get("ANTHROPIC_API_KEY" if provider == "claude" else "OPENAI_API_KEY")
        if fixture is None and not key:
            raise Denied("set the provider API key in the operator environment")
    cell = Cell(store.root)
    gateway = None
    try:

        async def git(*args, accepted=(0,)):
            result = await cell.execute([git_exe(), *args])
            if result.returncode not in accepted:
                log = store.output(session, "git diagnostic", result.stderr)
                raise Denied(
                    f"cell Git operation failed (labelled diagnostic {log}). Check the runtime with agentifc doctor"
                )
            return result

        if history:
            bundle = cell.root / "seed.bundle"
            bundle.write_bytes(store.data(history))
            await git("clone", "--template=", "--no-local", "-q", str(bundle), ".")
            # A normal clone creates local tracking refs for the checked-out branch only.
            await git(
                "fetch",
                "-q",
                "--update-head-ok",
                "--no-tags",
                str(bundle),
                "+refs/heads/*:refs/heads/*",
                "+refs/tags/*:refs/tags/*",
            )
            pointer = store.db.execute("SELECT ref FROM git_heads WHERE version=?", (history,)).fetchone()
            if pointer is not None:
                if pointer[0] is None:
                    await git("fetch", "-q", "--no-tags", str(bundle), "HEAD")
                    await git("checkout", "--detach", "-q", "FETCH_HEAD")
                else:
                    await git("symbolic-ref", "HEAD", os.fsdecode(pointer[0]))
                    await git("reset", "--hard", "-q", "HEAD")
        else:
            await git("init", "--template=", "-q", "-b", "main")
        for name, version in inputs.items():
            cell.put(name, store.data(version))
        if provider:
            gateway = Gateway(store, session, provider, model, key=key, fixture=fixture)
            await gateway.start()
            cell.sock = gateway.socket
            argv, env = agent_command(provider, cell, gateway, model, prompt)
        else:
            argv, env = command, {}
        result = await cell.execute(argv, env=env, port=gateway.port if gateway else None, timeout=timeout)
        transcript = store.output(session, "transcript", result.stdout + result.stderr)
        saved = {}
        if result.returncode == 0:
            captured = {name: (cell.work, name) for name in outputs}
            if save_history:
                if workspace:
                    await git("add", "--all")
                    unborn = (await git("rev-parse", "--verify", "-q", "HEAD", accepted=(0, 1))).returncode
                    changed = (
                        await git("diff", "--cached", "--quiet", "--no-ext-diff", accepted=(0, 1))
                    ).returncode
                    if unborn or changed:
                        await git(
                            "-c",
                            "core.hooksPath=/dev/null",
                            "-c",
                            "commit.gpgSign=false",
                            "commit",
                            "--allow-empty",
                            "-qm",
                            "AgentIFC workspace snapshot",
                        )
                pointer = await git("symbolic-ref", "-q", "HEAD", accepted=(0, 1))
                branch = pointer.stdout.removesuffix(b"\n") if pointer.returncode == 0 else None
                path = cell.tmp / "handoff.bundle"
                await git("bundle", "create", str(path), "HEAD", "--branches", "--tags")
                captured["@history"] = (cell.tmp, path.name)
            with store.write():
                head = store.head(session)
                label = store.event_label(head)
                for name, (root, filename) in captured.items():
                    data = read_output(root, filename)
                    saved[name] = store._version(
                        "write", "git-bundle" if name == "@history" else name, data, label, [head]
                    )
                if save_history:
                    store.db.execute("INSERT INTO git_heads VALUES(?,?)", (saved["@history"], branch))
                if workspace:
                    winner = store._replace_workspace(workspace, history, saved["@history"])
            if workspace and not winner:
                raise Denied(f"workspace advanced concurrently; unmerged bundle {saved['@history']}")
        return {"session": session, "code": result.returncode, "outputs": saved, "transcript": transcript}
    finally:
        try:
            if gateway:
                await gateway.close()
        finally:
            cell.close()
