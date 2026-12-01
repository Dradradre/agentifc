# Run an AgentIFC workspace

Commands below start at the project root. Running the developer test suite also needs a C compiler to build a native grading fixture. The first example runs offline. Model provider access and GitHub delivery are separate, explicit operator actions.

## Platforms

- **macOS** needs Git from Command Line Tools and `/usr/bin/sandbox-exec`. The profile gives the process a writable temporary checkout, a fresh home, system runtime reads and a connection to its own model gateway. Changes in Apple’s private Seatbelt interface can affect compatibility.
- **Linux** needs Git, `/usr/bin/python3`, bubblewrap (`bwrap`) and permission to create the required user namespaces. Run `uv run agentifc demo` in the intended worker image. Ubuntu can restrict unprivileged user namespaces through AppArmor. Configure the executable-specific bubblewrap policy on a dedicated worker if the distribution requires it. A refused sandbox launch stops the job. [bubblewrap](https://github.com/containers/bubblewrap) · [Ubuntu release notes](https://documentation.ubuntu.com/release-notes/24.04/)
- **Coding CLIs** are optional for the shell demo. The native adapters were exercised with Claude Code 2.1.323 and Codex CLI 0.171.0 on macOS and Ubuntu 24.04 ARM64. The launcher needs a standalone native CLI executable in PATH. A JavaScript wrapper that needs a copy of Node and modules under a private home requires a different toolchain image.
- **Storage** belongs on a local filesystem in the operator’s private directory. The vault contains plaintext secret artifacts. The database file uses mode 0600. Reserve the system toolchain directories for trusted, public runtime files.

Before using your own data, `uv run agentifc doctor --require-clis` runs an offline check of the OS sandbox, an independent Wasm grade and one model turn in each installed native CLI. Run `doctor --json` for machine-readable results. Missing CLIs are optional for shell-only use. The probes use synthetic data and loopback.

## Hand a checkout to another session

```sh
uv sync --frozen
work=$(mktemp -d)
ifc() { uv run agentifc --vault "$work/vault" "$@"; }

ifc init
printf '%s\n' 'Clamp page size to the inclusive interval [0, 100].' > "$work/issue.txt"
issue=$(ifc import "$work/issue.txt" --public)
ifc workspace pagination --create
ifc exec --workspace pagination --input "issue.txt=$issue" --out plan.txt -- \
    /bin/sh -c 'cat issue.txt > plan.txt'
ifc exec --workspace pagination --out plan.txt -- /bin/cat plan.txt
```

The first run snapshots the checkout. The second starts from that snapshot in a different temporary directory. The JSON result names a session, transcript, requested files and the committed bundle at `outputs["@history"]`. `ifc export VERSION` writes raw public bytes. `ifc trace VERSION` shows the owner the input and session edges. Keep traces on the control plane.

Each input path must be new in the checkout. To change an existing path, edit it inside the cell. Workspace snapshots include tracked files and unignored new files selected by Git. Use `--out` for a particular regular file, including a Git-ignored file. Explicit `--history` and `--save-history` let the operator choose individual bundle versions. Concurrent workspace updates use compare-and-swap. A losing writer reports the ID of its unmerged bundle and leaves the winner’s head in place.

Named workspaces preserve local branches, tags and detached HEAD across agents. A read-only command can create a new custody event while keeping the Git commit ID stable. An empty named workspace gets an initial commit on its first successful run. Automatic snapshots include unignored files and tracked changes. Git's index state, reflogs and stash stack are local to a cell.

To bring in an existing repository with commits, set `repo` to its path and use the operator shell from the example above. Supply `--public` only if the content and history reachable from **every** included ref may reach a provider.

```sh
git -C "$repo" bundle create "$work/seed.bundle" HEAD --branches --tags
bundle=$(ifc import "$work/seed.bundle" --public)
ifc workspace imported --create --from-bundle "$bundle"
ifc exec --workspace imported -- /usr/bin/git status --short
```

Raw Git bundles record a HEAD commit. If several branches point at it, Git chooses the initial branch at import. Subsequent AgentIFC snapshots also save the symbolic branch or detached state. Individual files, transcripts and Git bundles have an 8 MiB limit in this version. Grading accepts candidates up to 256 KiB.

## Run a provider-backed agent

With the workspace above, set the operator's provider keys through your usual credential manager. Supply `ANTHROPIC_API_KEY` for Claude or `OPENAI_API_KEY` for Codex, and set `AGENTIFC_CLAUDE_MODEL` or `AGENTIFC_CODEX_MODEL` to a model available to the account.

```sh
ifc claude --workspace pagination --out plan.txt 'Read issue.txt and refine plan.txt.'
ifc codex --workspace pagination --out plan.txt 'Check plan.txt against issue.txt and edit it if needed.'
```

The gateway sits inside the trusted parent. The CLI receives a short-lived local gateway token. On Linux a namespace-local relay reaches one Unix socket. On macOS Seatbelt permits outbound loopback traffic on the port assigned to that gateway. The gateway accepts a narrow provider-specific protocol. Claude Code uses a local Messages endpoint. Codex uses a custom Responses provider. The launcher disables the CLI’s inner approval layer inside the outer OS sandbox so unattended local commands work. [Claude Code gateway](https://code.claude.com/docs/en/llm-gateway) · [OpenAI Responses WebSocket mode](https://developers.openai.com/api/docs/guides/websocket-mode)

A literal command-line prompt is an operator-declared public input. To preserve the classification of a prompt already in custody, use `--prompt-from VERSION` in place of the positional prompt. A secret prompt or secret checkout makes the runtime refuse the model call. Use `ifc session NAME --parent SESSION` for a known fork, or `--opaque` for a resume with missing history. Keep the returned session ID and pass it as `--session ID` to continue the same lineage across runs. The API gateway supports a tested subset of each protocol. Remote tools, arbitrary endpoints and externally stored attachments lie outside that subset.

## Give a private test two publication slots

```sh
./examples/native-gate.sh
```

The script creates a private echo suite, submits two public shell programs, and prints `FAIL` then `PASS` after the release times. The first program returns success without producing the expected bytes. The grader catches that difference. Each native case starts in a fresh offline cell. The input is available inside it, and the expected output stays with the trusted harness.

Two suite formats are supported. The private Wasm suite accepts a single named export with up to eight signed i32 arguments and one signed i32 result. The candidate may be WAT text or Wasm binary.

```json
{"export":"limit","cases":[{"args":[133],"expect":100}]}
```

The native suite runs either `sh` or `native` and compares stdout byte-for-byte against the UTF-8 expectation. The candidate must also exit successfully.

```json
{"runner":"sh","cases":[{"stdin":"hello","stdout":"hello"}]}
```

Import the suite with `ifc import suite.json --trusted`. Import the public candidate with `ifc import candidate.wat --public`. A board created with `ifc board NAME --suite VERSION --family FAMILY --recipient RECIPIENT --bits 2 --interval 60` closes its slots 60 and 120 seconds after creation. Zero slots reserves a family with an empty public transcript. Reordering or repeating an independent test case preserves its budget identity. The owner assigns related secret suites a stable family. In this implementation a family has one board. A revision or a new recipient cannot silently open another budget for the same family.

| Operation | Who receives what |
| --- | --- |
| `ifc submit NAME 1 CANDIDATE` | The operator gets a reservation acknowledgement. A retry for the same candidate and slot reuses the reservation. |
| `ifc verdict NAME 1 --recipient RECIPIENT` | The pinned recipient's fixed result becomes available when that slot closes. |
| `ifc receipt NAME 1 --recipient RECIPIENT` | The operator gets a public verdict artifact with private provenance kept inside the vault. |
| `ifc serve NAME --recipient RECIPIENT` | A read-only loopback endpoint at `GET /verdicts` returns all closed positions in order. Its audience is anyone with access to that local endpoint. |

For optional GitHub delivery, set the board’s recipient to `github://OWNER/REPO/comments/COMMENT_ID` at creation. After the last slot closes, the operator can run `ifc deliver NAME` with a scoped `GITHUB_TOKEN`. This replaces the body of the specified existing issue comment with the complete fixed transcript. It performs one PATCH per invocation. Delivery time is chosen by the operator. [GitHub issue comment API](https://docs.github.com/en/rest/issues/comments#update-an-issue-comment)

## Revisit an execution

```sh
work=$(mktemp -d)
uv run agentifc demo --keep "$work/custody" --json > "$work/result.json"
receipt=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["receipt"])' "$work/result.json")
uv run agentifc --vault "$work/custody" trace "$receipt"
```

The trace includes private event IDs and names. The public receipt contains exactly four bytes. The benchmark and demo use synthetic data and logical time. User-created boards use wall-clock time with a durable high-water mark for observed deadlines.


## Upgrading a 0.1 vault

Close active 0.1 processes and operator services before switching versions. Keep a private backup of the closed vault. Version 0.2 migrates the SQLite schema on first open. Existing versions, votes, recipients and budgets are preserved. Older Git bundles retain their original bytes and use Git's initial branch selection. A migrated vault requires the newer binary.

The vault directory must belong to the operator and disallow group and other writes. Its database must be an owner-private regular file. Initialization publishes a complete database atomically, including when two operators try to initialize the same directory. A stopped operating-system process can leave its private temporary directory on disk. Store private workloads on appropriately protected storage.
