# Coordinator Hub

`scripts/t3-coordinator-hub.py` shows the open questions and the progress of all local Coordinators. It only reads. It takes no lock, stores nothing and offers no action. Agents follow [the skill](../skills/t3-coordinator-hub/SKILL.md).

## Input

One JSON object from `--input FILE` or `--input -`, at most 1 MiB:

```json
{"version": 1, "roots": ["/absolute/workspace/root"],
 "texts": [{"key": "<64 hex characters from pending>", "question": "…", "recommendation": "…"}]}
```

- `roots`: up to 200 absolute paths. A folder outside Git, a missing folder and a repository without groups are ignored. Worktrees of one repository count once.
- `texts`: up to 200 entries. Each field is one line of at most 120 characters with Chinese text and without paths, links or credentials.
- A key names one exact version of a decision. If anything in the decision or its question changes, the text no longer appears.
- Without `--input` the current repository is the only root.

## Commands

| Command | Result |
| --- | --- |
| `pending [--offset N]` | Up to 20 open questions as JSON, with their original text for the agent |
| `digest` | The Chinese Markdown digest |
| `open [--t3-preview] [--idle SECONDS]` | Starts the panel. `--t3-preview` prints JSON for `preview_open` |
| `open-external` | Opens the same panel in the system browser. Reads that JSON from stdin |

## Which questions are listed

Every recorded question of an active group, unless the records prove that it ended: it was closed or answered, the Worker continued, or the task was cleaned up later. Unclear cases stay in the list. A confirmation that can still be rejected after the cleanup also stays.

## When a Coordinator is marked

- At once: a failed or blocked task, a request on hold, contradictory results, or a Worker whose automatic reminder gave up.
- After 15 minutes: a message that was not delivered, a result that did not reach the progress record, or a request that makes no progress.
- Never: a record that cannot be read or a value that this version does not know. These give one quiet notice for the repository.

## Limits

- A scan reads at most six repositories at a time. Each has 8 seconds, and the whole scan has 12 seconds. A repository that is too slow gives a notice, and the others are shown.
- Measured with temporary repositories of three questions each, slowest of three runs: 12 repositories in 0.55 s, 30 in 0.88 s and 61 in 1.61 s. None was partial.
- The digest shows 10 questions and 12 Coordinators in at most 8000 characters and says how many it left out.
- Groups on linked machines are not included.
- The panel listens on `127.0.0.1` only, needs the token of its launch link and closes after 30 idle minutes.
- Titles with local paths, links or credentials are shortened. A secret that looks like ordinary words cannot be recognized.

## Opening a Coordinator

- The Hub uses the thread link that T3 wrote for the Coordinator, with or without escaped colons, and only if it names the current thread.
- The links of the digest are native T3 thread links. Follow them in the chat.
- In T3's built-in Browser, a click on `打开 Coordinator` did not open the thread. The Browser aborted the request to the `t3-thread://` address (`net::ERR_ABORTED`), and the panel stayed as it was. Checked with a real click on 2026-12-25 in a background tab of T3 Code (Beta).
- `复制链接` worked in the same tab. If the clipboard is not available, the panel shows the link as text.
