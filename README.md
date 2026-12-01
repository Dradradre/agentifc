![AgentIFC. Public issue 014 sees exactly two scheduled results, FAIL and PASS. The private test record stays sealed.](docs/media/issue-014.svg)

**Let one coding agent start a public fix and another finish it against private tests.** AgentIFC keeps the Git handoff, the model connection and the test result under one information-flow policy.

Imagine someone opens an issue on your public repo. Claude Code proposes a fix. Your internal tests fail. Codex needs enough information to finish the job, and the customer data in the failure log belongs inside your company. Which part of that failure can travel back to the issue?

In the demo, the owner authorizes two answers of one bit each. After the first `FAIL`, a separate checker finds an example in the **public** specification. Codex uses that evidence to repair the patch. The second slot releases `PASS`. The public patch keeps its untrusted label throughout.

<details>
<summary>한국어로 쉽게 읽기</summary>

공개 깃허브에 올라온 버그를 AI가 고친다고 하자. 회사 안에서 테스트하면 왜 실패했는지 알 수 있지만, 그 로그에는 고객 정보가 들어 있을 수 있다. 그렇다고 결과를 전부 가리면 다음 AI가 수정을 이어가기 어렵다.

AgentIFC에서는 회사가 미리 허용한 횟수만큼 통과·실패를 알려준다. 다음 AI는 누구나 볼 수 있는 예제로 문제를 다시 확인하고 코드를 고친다. 공개 자료만으로 원인을 찾기 어려운 건 담당자에게 남긴다.

</details>

## Reproduce a real bug in jo

Claude Code starts from the commit immediately before the fix for jo issue 65 and adds a regression test. Codex takes over the Git checkout after the private examiner returns `FAIL`. The public issue contains enough evidence to fix how jo nests JSON loaded from a file. The upstream test suite has 23 cases. [Original issue](https://github.com/jpmens/jo/issues/65) · [Upstream fix](https://github.com/jpmens/jo/pull/131)

With a C compiler, Git, uv and both coding CLIs installed, run

```sh
uv run --frozen agentifc jo65 --trials 3 --output dist/jo65-run
```

Use a new output directory each time. The default replays fixed edits through the installed CLIs. It compiles both versions, runs the upstream tests and checks the exact bytes returned by the verdict endpoint. Each trial saves a patch and a TAP test record. To use live models, supply both provider API keys and model IDs. [Measurements and live command](docs/jo65.md)

## Run issue 014

From this checkout, with Python 3.11+, [uv](https://docs.astral.sh/uv/), Git and a supported OS sandbox installed, run

```sh
uv sync --frozen
uv run agentifc demo
```

That runs a complete offline example with real Git, OS isolation and private grading. On macOS it uses Seatbelt and Command Line Tools. On Linux it uses bubblewrap, user namespaces and a system Python 3. See the [platform notes](docs/field-guide.md#platforms).

If Claude Code and Codex CLI are on your PATH, put both through the same handoff

```sh
uv run agentifc demo --real-clis
```

![Terminal replay. Claude Code commits the first patch. The private gate releases FAIL, private notes are denied, Codex commits the repair, and the gate releases PASS.](docs/media/terminal.gif)

*Captured from the installed CLIs using scripted model replies on loopback. Both CLIs execute their own shell tools. Both verdicts come from running the submitted code. The demo advances a logical clock between slots.*

For an unscripted repair, `uv run agentifc demo --live-repair MODEL` uses the same failing Claude seed and asks the installed Codex CLI to repair it with a live model. This mode needs an operator-supplied OpenAI API key. It reports the actual outcome, including a second failure.

## Follow one failure

| Who can see it | What happens after the first patch |
| --- | --- |
| Private examiner | Checks each private input in a fresh instance. The trusted harness holds the expected answers. |
| Public issue | Receives the first scheduled result, `FAIL`. The board offers the same two positions even if a submission never arrives. |
| Codex | Opens Claude Code’s labelled Git bundle and a public diagnostic. The documented range is 0–100, so a public test can independently show what happens with 101. |
| Maintainer | Gets a trace from the final receipt back to the candidate, private suite and public evidence. A failure that only private evidence explains goes to the maintainer for review. |

A checkout inherits the labels of everything it was given. Renaming a file, committing it or opening the bundle with a different CLI carries those labels forward. An unknown model continuation closes the public model connection for that session. The independent examiner is the narrow place where a secret-dependent answer can be released.

## Measure the cost of keeping a secret

```sh
uv run agentifc bench
```

Four paired synthetic tickets cover a first-pass fix, a publicly diagnosable failure, a private-only rule and a resume with missing history. Here is the result at a two-slot budget.

| Policy | Tickets completed | Tickets left for review | Raw private payloads at mock sink |
| --- | ---: | ---: | ---: |
| Unrestricted control | 3 / 4 | 1 | 5 |
| Sticky whole-session labels | 0 / 4 | 4 | 0 |
| AgentIFC with the scheduled gate | 2 / 4 | 2 | 0 |

The same AgentIFC fixtures finish 0 / 4 with zero slots and 1 / 4 with one. These are policy measurements on fixed candidates. Model success on other repositories needs a separate experiment. The unrestricted control sends synthetic data to an in-memory observer. A completed ticket must pass both the public contract and the private suite. Per-ticket records from `bench --json` include the repair digest and the final scheduled transcript, including unused slots. To replay your own WAT or Wasm repair across all three policies, pass `bench --repair-candidate FILE`.

## Use it on a workspace

The operator imports files, selects a model and names a workspace. Each agent gets a fresh checkout plus a private home. The next agent picks up the versioned Git bundle when the previous run succeeds. All model-bound inputs must be public. Local offline commands can work with secret inputs.

- [Field guide](docs/field-guide.md) · Run a shared checkout, configure a provider, create a release board and read a trace.
- [Security model](docs/security-model.md) · Inspect the trust assumptions, release bound, stateful API handling and relationship to prior work.
- [Run a native grading example](examples/native-gate.sh) · Enforce a private shell test and view the two-slot result locally.

```sh
uv run pytest -q
uv run ruff check .
```

For a setup check, `uv run agentifc doctor --require-clis` exercises both installed agents on loopback. The [verification workflow](.github/workflows/verify.yml) also runs the policy suite and installs the built wheel outside the checkout.

The runtime uses the [MIT license](LICENSE). The jo replay patch includes upstream source under [GPL-2.0-or-later](src/agentifc/cases/jo65/COPYING).
