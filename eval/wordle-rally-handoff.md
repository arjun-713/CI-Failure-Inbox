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
