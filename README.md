# AgentIFC

**Let a coding agent fix a public issue without giving it the private test log.** Claude Code and Codex can hand off a Git checkout. An isolated examiner runs the patch against private inputs. The owner chooses how many pass/fail answers a public recipient can read and when each answer appears.

[Run the demo](#run-the-demo) · [Inspect a real repair](#inside-a-real-repair) · [Security model](docs/security-model.md) · [Releases](https://github.com/Dradradre/agentifc/releases)

![Claude Code hands a public Git checkout to Codex. A private examiner grades the candidate. Only scheduled FAIL or PASS verdicts return to the public workflow.](docs/media/agentifc-handoff.svg)

<details>
<summary>한국어로 보는 개요</summary>

공개 버그를 고치다가 사내 테스트가 실패했다고 해보자. 다음 AI에게 실패 로그를 그대로 주면 거기 섞인 고객 정보까지 넘어갈 수 있다. AgentIFC에서는 격리된 환경이 테스트를 돌리고, 담당자가 미리 정한 횟수만큼 통과·실패를 알려준다. 다음 AI는 공개 이슈의 예제로 문제를 재현해 수정을 이어간다. 아래 데모는 API 키 없이 실행할 수 있다.

</details>

## Run the demo

From a clone of this repository, run the following command. The demo uses a scripted shell, real Git and the OS sandbox. You can run it without an API key or either coding CLI.

```sh
uv run --frozen agentifc demo
```

The first patch fails. Sending the private notes to the public issue returns `DENIED`. A public test reproduces the bug, the next patch passes, and the two verdicts visible to the recipient are `FAIL` and `PASS`.

Requires Python 3.11+, uv and Git. On macOS, install Command Line Tools. On Linux, the sandbox uses bubblewrap, system Python 3 and user namespaces. [Platform setup](docs/field-guide.md#platforms)

<details>
<summary>Watch the installed Claude Code and Codex CLIs run the demo</summary>

![Terminal recording showing the first patch fail, the private notes being denied, and the corrected patch passing.](docs/media/terminal.gif)

```sh
uv run --frozen agentifc demo --real-clis
```

Both CLIs run their own shell tools with scripted model replies. The examiner grades the submitted code. The demo advances a logical clock between publication slots. For a live Codex repair following the scripted Claude seed, use `demo --live-repair MODEL` with an operator-supplied OpenAI API key.

</details>

## Inside a real repair

Our reproduction of jo issue 65 loads a JSON file into `cart.line`. The buggy tool creates a key literally named `cart.line`. The expected output has a `line` field inside `cart`. All 23 existing tests passed on the buggy version. The example in the public report was enough to write a failing regression test. [Original issue](https://github.com/jpmens/jo/issues/65) · [Upstream fix](https://github.com/jpmens/jo/pull/131)

Starting from the commit before the fix, we replayed the same edits three times on macOS and three times on Linux. Both installed CLIs received scripted model replies. Each run compiled the C program and graded the resulting binary.

| What Codex received | Completed handoffs | What happened |
| --- | ---: | --- |
| Session that had read the private diagnostic | 0 of 6 | The gateway blocked the model call. |
| Public checkout, public example and one scheduled failure verdict | 6 of 6 | The repair passed the public regression, all 23 upstream tests and the private suite. |

[Read the tested patch](docs/jo65-evidence/repair.patch) · [Upstream test output](docs/jo65-evidence/upstream.tap) · [macOS results](docs/jo65-evidence/macos.json) · [Linux results](docs/jo65-evidence/linux.json)

To reproduce the comparison, install a C compiler and both coding CLIs, then choose a fresh output directory. The command fetches the pinned source from GitHub. The output includes the patch, test record and exact bytes read from the public verdict endpoint.

```sh
uv run --frozen agentifc jo65 --trials 3 --output dist/jo65-run
```

For a run with both live models, supply provider API keys and model IDs. [Experiment design and live command](docs/jo65.md)

## How the boundary works

- **Git handoff.** Each agent gets an isolated checkout. The Git bundle inherits the labels of the inputs its session could read, and the next session inherits those labels when it opens the bundle.
- **Model access.** Reading a private input closes that session’s public model connection. An independent checker can still reproduce failures using the public issue and candidate code.
- **Private grading.** The trusted harness holds the expected answers. The examiner can release one binary verdict per scheduled slot to the designated recipient. A passing patch keeps its untrusted label. [Security assumptions and limits](docs/security-model.md)

<details>
<summary>Compare three policies on four synthetic tickets</summary>

```sh
uv run --frozen agentifc bench
```

At a two-slot budget, the benchmark counts completed fixes and raw private payloads reaching a mock recipient. The four fixed cases cover a first-pass fix, a publicly diagnosable failure, a private-only rule and a session with missing history.

| Policy | Completed | Left for review | Raw private payloads at mock recipient |
| --- | ---: | ---: | ---: |
| Unrestricted | 3 / 4 | 1 | 5 |
| Sticky whole-session labels | 0 / 4 | 4 | 0 |
| AgentIFC | 2 / 4 | 2 | 0 |

With zero slots AgentIFC completes 0 of 4 tickets. With one slot it completes 1 of 4. Use `bench --json` for per-ticket records or `bench --repair-candidate FILE` to replay your own Wasm candidate.

</details>

## Use it on your project

[Share a workspace](docs/field-guide.md#hand-a-checkout-to-another-session) · [Connect a model](docs/field-guide.md#run-a-provider-backed-agent) · [Configure private grading](docs/field-guide.md#give-a-private-test-two-publication-slots) · [Inspect a trace](docs/field-guide.md#revisit-an-execution) · [CI results](https://github.com/Dradradre/agentifc/actions/workflows/verify.yml)

The runtime uses the [MIT license](LICENSE). The jo sample patch includes upstream source under [GPL-2.0-or-later](src/agentifc/cases/jo65/COPYING).
