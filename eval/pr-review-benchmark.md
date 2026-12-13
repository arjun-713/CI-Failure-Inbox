# Comparing PR reviews on one merged change

**Use Qwen3.5 9B for routine reviews on this Mac.** It covered the main change without API charges. GPT-6 Luna was faster and described the regression test more precisely. Reserve it for a second opinion when a missed detail would matter.

## What we measured

On December 13, 2026, each model reviewed [wordle-rally PR #1](https://github.com/arjun-713/wordle-rally/pull/1/files) once. The head was `59993beb6ffa1377a598e8aea1c96349b4cd5f32` and the base was `d74147a72380e7543de50ffd0d2bee32847ad655`. The same review instructions, structured output schema, title and all three text patches went to each model. The change had 52 insertions and six deletions. Neither input was clipped.

| Observed result | Qwen3.5 9B Q4_K_M | GPT-6 Luna |
| --- | ---: | ---: |
| Time to saved review | 28.4 s | 6.8 s |
| Changed files correctly cited | 3/3 | 3/3 |
| Facts covered, using the checklist below | 5/6 | 6/6 |
| Suggested checks | 2 | 2 |
| Words in review prose | 255 | 203 |
| OpenAI usage for this review | None | One completed review request |

Luna returned the review about 4.2 times as quickly. Time includes fetching GitHub data, generation and saving locally. Qwen was already loaded in llama.cpp on a 16 GB MacBook Air M5 with an 8,192-token context and reasoning off. Luna used the Responses API with low reasoning effort. The calls happened at different times, so network conditions can affect the comparison. Word counts split summary, observation details, coverage and suggested checks on whitespace. They exclude metadata and filenames used as headings.

## How the reviews matched the diff

I checked each point manually against the patch after collecting both responses. Each row counts once toward coverage. This checklist measures which facts appear in the review. It does not measure bug detection.

| Fact from the patch | Qwen | Luna |
| --- | --- | --- |
| Names all three fields, `ips`, `bannedIps` and `banned` | Yes | Yes |
| Explains how `publicRoom` removes them before the spread | Yes | Yes |
| Identifies the added exclusions in the `PublicRoom` type | Yes | Yes |
| Identifies the host, player and spectator cases | Yes | Yes |
| Describes checks for both IP strings and field names in returned views | Yes | Yes |
| Explicitly describes assertions for both the stored player IP and the stored banned IP | Partial | Yes |

Qwen recognized that internal data existed. It proposed checking the `secret` helper, but omitted the two explicit storage assertions when describing coverage. Partial coverage earns zero for that row. Luna identified those assertions and correctly scoped the test to views returned by `roomAction`.

**Accuracy.** Both summaries were loose about the type change. Only the `PublicRoom` declaration changed in the type file. Qwen also overstated the guarantee from TypeScript's `Omit`. The runtime exclusion comes from destructuring in `publicRoom`. It described field checks as operating on the JSON string, while the test checks the keys directly on the returned object.

**Usefulness.** Both suggested checking other client-facing response paths. Luna paired its checks with expected outcomes, though one mostly repeats the new regression test. Qwen's caching concern was hypothetical. The patch gave no evidence of a cache problem. Neither review claimed to have executed the test.

## Limits and cost

This is one small change with an explicit regression test. It cannot establish general performance on unrelated PRs, larger changes, or CI diagnosis. No tests from the reviewed repository were run and no GitHub comments were posted. No paid model was used to grade the reviews. The original cloud call's token counts were unavailable, so there is no verified dollar amount. New successful cloud reviews record input and output token counts when the API provides them.

Open **Pull requests → Saved reviews → Compare** to inspect both responses for the same head and base without generating another review. Saved results live in the connected account's local workspace and are removed on disconnection.
