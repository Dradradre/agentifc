# What can cross from a private test into a public issue?

The operator chooses a public recipient, a suite and a number of publication slots before grading starts. A recipient who reads only the logical board transcript learns at most one binary choice per slot. A board with two slots has four possible final transcripts. `FAIL, PASS` is one of them.

## Which code has authority?

| Component | Authority and assumptions |
| --- | --- |
| Operator and vault | Classify imports, assign suite families, choose recipients, set clocks and authorize provider access. The account, SQLite database, Python runtime, host toolchain and OS must be trustworthy. A user with direct vault access can read the secrets and change policy. |
| Coding CLI and its children | Treat issue text, candidate code, Git history, model output and the agent as untrusted. Project a fresh checkout with explicit inputs. The cell has a private home. The OS mediates filesystem and network access. |
| Model gateway | Accept a per-cell token and check the current session label for each request. Only public sessions may reach the selected provider. Bind replays to known response IDs or recorded opaque state. Fully inline client items can travel as fresh content. Opaque provider item IDs, reasoning state and response IDs require known ancestry. Provider and TLS behavior form part of this assumption. |
| Examiner | Run a public candidate with private inputs. Check the answer in trusted code outside the candidate. Only this gate can create a public verdict version with private ancestors. |
| Observer | Can poll the public board at any time. Cannot read submissions, durations, reservations, operator errors, private artifact IDs, traces or the vault. The optional GitHub comment contains the final transcript. |

The account running AgentIFC must control its processes and their working directories. A host administrator, a compromised OS or evaluator, another process with access to the operator’s files, clock manipulation by a malicious owner, and replacement of the vault from a backup are outside this model. CPU contention, scheduling, power, disk exhaustion and network timing are also outside the logical transcript bound. Do not expose the operator CLI as a public service.

On Linux the namespace gets selected system runtime directories, a temporary checkout and the selected executable. Source trees under `/usr/src` and local installations under `/usr/local` are outside the default mounts. Linux uses bubblewrap parent-death handling. On macOS a supervisor watches a pipe held by the operator process and terminates the sandboxed process group when the pipe closes. Cancelling an asynchronous run waits for cleanup before releasing the checkout. These mechanisms operate on the managed process tree.

## Where a label comes from

Every artifact version has two independent flags. `SECRET` tracks confidentiality. `UNTRUSTED` tracks integrity. A session accumulates both flags as inputs are made available to it. Import defaults to `SECRET/UNTRUSTED`. Operators can explicitly mark an input public or vouch for its source. All agent-produced patches stay untrusted, including patches that pass the private tests.

The runtime labels everything a cell **could have read** from its admitted inputs. A trace edge records that conservative dependency. It cannot identify which sentence inspired a tool call. The approach can over-label unrelated outputs. Splitting a private computation into an independent examiner and keeping public diagnostics in a separate session is the mechanism that recovers utility.

An immutable version ID points to content and parent events. Independent imports can contain identical bytes and have different labels. The vault can deduplicate their bytes without merging their identities. A workspace head points to a labelled Git bundle. Checkout, atomic file replacement, commits and repacking inside a cell stay under the cell’s joined label. Bundle projection covers managed histories. Ordinary checkouts started outside the launcher are outside its custody. [Git object storage](https://git-scm.com/book/en/v2/Git-Internals-Git-Objects)

The model gateway checks a session’s accumulated label even if the next request omits the text of earlier turns. A known fork inherits the parent’s label and a snapshot of known provider continuations. An unknown previous response or unrecognized opaque continuation raises the lineage to `SECRET/UNTRUSTED`. Future attempts with an empty continuation are still denied. Unsupported request fields, hosted tools and file references are refused. A provider protocol change may stop a supported workflow until the adapter is updated. [Responses WebSocket mode](https://developers.openai.com/api/docs/guides/websocket-mode)

## How a slot closes

1. The owner imports a private trusted suite, pins a recipient and assigns a family. Both the canonical suite digest and the owner-assigned family are unique within a vault. The owner has responsibility for recognizing semantically equivalent revisions.
2. A write transaction reserves a numbered slot for one public candidate. Competing candidates cannot both acquire it. Reordered and duplicate independent cases share the same budget identity. A retry with the same version reuses the reservation. A fresh session, a Git fork or a second import cannot create an extra slot.
3. The Wasm grader creates a fresh store for every case. Candidate imports are forbidden, and fuel, memory, table sizes, candidate size and subprocess duration are bounded. The Wasm worker also caps CPU time, disables core dumps and applies a 512 MiB address-space ceiling on Linux. The native grader uses a fresh offline OS cell per input with time, output and individual file-size limits. Expected answers stay in the trusted comparer. Returning exit code zero is insufficient to pass. [Wasmtime security model](https://docs.wasmtime.dev/security.html)
4. The board accepts a completed result only before its deadline. The fixed default is `FAIL` for a missing, late, interrupted or failed submission. The board exposes neither a pending value nor an empty marker for a closed slot. A durable clock high-water mark keeps an observed deadline closed after a process restart or a backwards wall-clock adjustment.
5. The public endpoint emits the closed positions in order, with one of two strings in each position. Private diagnostics and retry counts have no public field. The public artifact `PASS` certifies only the specific tested predicate. It grants the candidate no new permissions.

The budget is global to a secret family **in a vault**. Reinitializing a vault or opening multiple deployments for the same underlying secret requires coordination by the owner. No distributed privacy accountant is provided. The fixed release times refer to availability from the local board. Manually choosing when to send a GitHub PATCH is an additional observable action under the operator’s control.

## How repair works after FAIL

The public checker receives the issue, the public candidate and the scheduled verdict. It independently runs public cases. A diagnostic based entirely on those inputs may go to the repair agent. In issue 014 it gives the two documented boundary examples. The private runner never returns a line number, filename, test name or exception. Even a filename and line number selected by a private failure could convey information beyond the slot budget.

When only a private rule explains a failure, the bounded workflow ends in review. A human can inspect private artifacts inside the trust boundary. Any broader release requires a separate owner decision. Valid JSON, a model summary and a passing test do not upgrade the trust of externally authored code.

## How to read the comparison

Tether infers effects from observed system calls, enforces stateful policies and uses Lean to verify policy properties. Its evaluation already includes benign-task impact. AgentIFC explores a more specific question about two stock CLIs handing off a Git history and recovering from a private failure under a fixed publication budget. The included benchmark compares three local policy modes. A head-to-head evaluation with Tether remains open. [Tether paper](https://arxiv.org/abs/2611.25599)

AgentLoupe binds agent interactions to kernel resources and tracks them across process lineages for observability. OpenAPPA documents harness hooks, file labels, subagent returns and sandbox dependencies across integrations. AgentIFC uses conservative cell-level dependencies, a versioned workspace and an independent release board. The repair cases here are a way to test that design on its own terms. [AgentLoupe paper](https://arxiv.org/abs/2610.23233) · [OpenAPPA coding-agent boundaries](https://www.openappa.com/coding-agents)

The distinction between releasing information and vouching for integrity is established information-flow work. AgentIFC is an executable research prototype. Its tests exercise selected properties and platform configurations. It carries no formal verification result or independent security audit. [Robust declassification and qualified robustness](https://www.cs.cornell.edu/andru/papers/robdecl-jcs/robdecl-jcs.pdf)
