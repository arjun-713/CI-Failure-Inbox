# Wordle Rally delivery test

On December 18, 2026 the inbox delivered one repair brief to an existing Wordle Rally Codex thread. The original receipt check reported uncertain delivery. The new messages in that thread independently confirmed delivery.

## Routing and intake

The picker initially missed the primary thread. Its index pointed to the parent of `a17f6e7d8c` on `main`, and its last activity was 31 seconds before the commit. A child thread also appeared in the index. After filtering subagents and checking the parent commit, the picker recommended one Codex thread without a supplied session ID. Authorship remains an inference.

The test driver paired that recommendation to the exact temporary branch and workflow commit in an isolated database before pushing. It imported the push run explicitly. The normal background watch targets pull requests. Anonymous log access failed, so the driver supplied the job log via the signed-in GitHub CLI to the inbox importer.

## What reached Codex

The [first job](https://github.com/arjun-713/wordle-rally/actions/runs/50271068735/job/155053291358) failed deliberately. Local Qwen3.5 9B selected line 136 and classified the failure in two stages without fallback. The automatic relay sent this brief once.

```text
Fix this CI failure and confirm the check passes.

arjun-713/wordle-rally@468e33c0cf (ci-inbox-probe-wud9isl1)
CI Inbox delivery check / Package name (intentional probe) · test failure
L136  "AssertionError: 'word-rally' != 'word-rally-probe'"
https://github.com/arjun-713/wordle-rally/actions/runs/50271068735/job/155053291358
```

The read-only Codex turn queried tool availability, explained the mismatch and returned the job link. It made no edits. The original verifier expected a fixed acknowledgment. Inspection of new events found one exact prompt, one assistant reply containing the job URL and one completed turn. The revised verifier accepted the replies in an offline reconstruction of the CLI event stream. No second prompt was sent.

## Recovery

The [second job](https://github.com/arjun-713/wordle-rally/actions/runs/50271068735/job/155055928655) used the correct expected value by design. After reopening SQLite, the inbox recorded attempt two against the same incident and set `passed_on_rerun`. Reimporting the jobs queued zero additional events. There was one incident and one repair request. The temporary branch was removed locally and remotely. Wordle Rally’s `main` stayed at `a17f6e7d8c`.

This run tested delivery and recovery. It did not exercise an unattended PR watch, establish attribution for an arbitrary new branch, or test an autonomous code fix.

## Autonomous repair on a second temporary branch

The local push watcher selected the primary Codex session before the branch was created. The initial commit introduced a scoring regression and a workflow that checked bonus and flat points for all six guesses. The test operator pushed the failure and observed the watcher. No manual import, prompt, fix, or rerun was needed.

| GitHub Actions job | Commit | Observation |
| --- | --- | --- |
| [Initial failure](https://github.com/arjun-713/wordle-rally/actions/runs/50283063732/job/155093949447) | `619ddab6b6` | Local Qwen3.5 9B cited lines 150, 152 and 162. The first bonus guess scored 7 instead of 6. |
| [Repair passed](https://github.com/arjun-713/wordle-rally/actions/runs/50283197051/job/155094406743) | `8665360573` | All 12 unchanged assertions passed on the first attempt of a new run. |

Codex requested publication of a one-line correction in `lib/scoring.ts`, changing `8 - attempt` to `7 - attempt`. The watcher executed the scoped Git action and linked both jobs to one incident in the local dashboard. No other file changed in the repair. The temporary branch was removed and main stayed at `a17f6e7d8c`. This was one deliberately introduced bug in a trusted branch. The result demonstrates the complete path for this case, without establishing a general repair success rate.
