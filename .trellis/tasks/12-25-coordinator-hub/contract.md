# Coordinator Hub: frozen Stage 2 contract

`design.md` decides behavior. This file only fixes the names and shapes that the implementation and the business tests share. If the two disagree, stop and report it. All paths are relative to `plugins/t3-workflow/`.

## Ownership

| Owner | Files |
| --- | --- |
| Implementation | `coordinator_hub/*.py`, `coordinator_hub/web/*`, `scripts/t3-coordinator-hub.py`, `tests/test_coordinator_hub_unit.py` |
| Business tests | `tests/test_coordinator_hub.py`, `tests/test_coordinator_hub_rules.py`, `tests/test_coordinator_hub_web.mjs`, `tests/coordinator_hub_support.py` |
| Host | Everything else: skill, reference, installer, READMEs, `CLAUDE.md`, `tests/test_install.py`, this file |

`test_coordinator_hub_rules.py` holds the guard tests that `design.md` and `implement.md` name for the rules. They run through the entry points below, so they do not depend on module internals. Unit tests of private functions, the inventory of drift codes in `health.py` and the pin of the imported `sidebar/records.py` names belong to `test_coordinator_hub_unit.py`.

No existing Python module may change.

## Command line

`python3 -B scripts/t3-coordinator-hub.py <command>`

- Exit code 0 is success, also for a partial result. Exit code 2 is invalid input or invalid arguments. Exit code 1 is any other failure.
- An error is one line on stderr that starts with `t3-coordinator-hub: `. It never holds a path, a token, a traceback or the refused text.
- `--input FILE` or `--input -` is accepted by `pending`, `digest` and `open`. Without it the current directory is the only root. `serve` always reads the validated input from stdin.

`pending [--offset N]` prints one JSON object:

```json
{"version": 1, "offset": 0, "remaining": 0, "partial": false,
 "decisions": [{"key": "<64 lowercase hex>", "repo": "…", "title": "…", "question": "…",
                "options": ["…"], "recommendation": "…"}]}
```

`decisions` has at most 20 entries. `remaining` is the number that follow this page. `question` and `recommendation` are null and `options` is empty if the original is unavailable.

`digest` prints Markdown. Tests rely on these parts only, not on the layout around them:

- `Coordinator 总控台` in the title
- a section heading `待你答复` with its entries, then a section heading `整体进度`
- for each decision: repository, title, the waiting text, the question, the recommendation as `建议：…`, and the link or the sidebar sentence
- for each progress row: repository, title, status text or problem sentences, `第 N/3 阶段` if the row has a track, and the link or the sidebar sentence
- `N 个空闲协调器` if N is above zero
- `另有 N 项待答复未列出` and `另有 N 个协调器未列出` for entries beyond the limits
- `全部已处理，暂无待你答复` if nothing is pending and the result is complete, or the partial sentence of section 9 of the design

`open --t3-preview` prints one line, the JSON object of `loopback.preview_request`. `open` without it prints the URL and opens the browser. `open-external` reads that JSON object from stdin.

`scan` is internal. It reads one JSON string, the root, from stdin and writes JSON lines. It must also run through `runpy.run_path(script, run_name="__main__")` with `sys.argv[1:] == ["scan"]`, so that a test can install an audit hook first. The caller starts it as the leader of its own session, because its alarm kills the whole process group.

## View model: `GET /api/state`

```text
schemaVersion  1
generatedAt    UTC time, YYYY-MM-DDTHH:MM:SSZ
status         "ready" | "unavailable"
partial        boolean
notices[]      strings
decisions[]    key, repo, title, question, recommendation, explained, original, waitedText, link
coordinators[] id, repo, title, state, statusText, track, branch, pr, dispatcher, others, problems, link
```

| Field | Shape |
| --- | --- |
| `question`, `recommendation` | Strings for the default view. `recommendation` starts with `建议：` if a text matched. Otherwise the two hold the sentences of the table in section 5 |
| `explained` | true only if a supplied text matched |
| `original` | null, or `{"question": string, "options": [string], "recommendation": string}` |
| `waitedText` | `刚刚提出` below one minute, `已等待 N 分钟`, `已等待 N 小时` from one hour, `已等待 N 天` from one day, each rounded down, or `等待时长未知` |
| `link` | A canonical `t3-thread://v2/<environment>/<thread>` string, or null |
| `state` | `abnormal`, `waiting`, `running`, `unknown` or `idle` |
| `statusText` | For `abnormal` the first problem sentence. Otherwise a text of section 6. `另有 N 项` can follow after ` · ` |
| `track` | 1, 2, 3 or null |
| `branch` | string or null |
| `pr` | `{"text": string, "url": string or null}` |
| `dispatcher` | One of the three sentences of section 6 |
| `others`, `problems` | Lists of strings, `problems` without repetition, the oldest cause first |

A notice is `<repository>：部分记录暂时无法读取`, `<repository>：有一项状态暂时无法识别` if an unknown value is the only reason, or `<repository>：暂时无法读取` for a failed repository. Each repository has at most one.

The order of `decisions` and `coordinators` is the display order. Idle rows come last.

## Page

`web/app.js` is an ES module without imports.

- `export function safeLink(value)` returns the value if it is a canonical `t3-thread://v2/…` link or an exact `https://github.com/<owner>/<repo>/pull/<number>` URL, and `''` otherwise.
- `export function start({document, location, fetch, clipboard, matchMedia})` wires the page, starts the first request and returns `{refresh, ready}`. `ready` is a promise that settles after the first response is shown. `refresh()` returns a promise that settles after its response is shown or dropped. While a request is active, `refresh()` starts no second one and returns the active promise.
- `clipboard` can be undefined. `matchMedia` can be undefined.
- The module calls `start` by itself only if a global `document` exists.
- The token is `location.hash` without `#`. The request is `fetch('/api/state', {headers: {'X-Panel-Token': token}, cache: 'no-store'})`. It uses `ok`, `status` and `json()` of the response.

`app.js` uses only this part of the DOM, so that a small fake DOM is enough:

- `document`: `getElementById`, `createElement`, `createElementNS`, `documentElement`, `activeElement`
- an element: `append`, `replaceChildren`, `setAttribute`, `getAttribute`, `removeAttribute`, `textContent`, `className`, `classList` (`add`, `remove`, `toggle`, `contains`), `hidden`, `addEventListener`, `focus`
- an event: `key`, `preventDefault()`. Listeners sit on the element itself. There is no delegation, `closest`, `querySelector` or `dataset`

`index.html` contains these IDs of the approved mockup: `lensSwitcher`, `tab-decisions`, `tab-progress`, `countDecisions`, `countProgress`, `refreshBtn`, `themeToggle`, `themeIcon`, `lens-decisions`, `lens-progress`, `decisionList`, `activeCoordList`, `idleWrap`, `idleToggle`, `idleToggleLabel`, `idleCoordList`, `emptyState`, `errorState`, `retryBtn`, `emptyToProgress`, `syncText`, `toast`. It adds `loadingState`, `partialNotice`, `emptyTitle`, `emptyDesc`, `decisionsHeading` and `progressNote`.

Elements that `app.js` creates keep the class names of the mockup. Tests rely on these:

| Element | Hook |
| --- | --- |
| Decision | `article.decision-item` with `data-key`. Inside: `.decision-repo`, `.decision-wait`, `.decision-question`, `.decision-rec` |
| Original text | `button.original-toggle` with the text `查看原文` and `aria-expanded`, and `.original-text` with `hidden` |
| Coordinator | `.coord-group` with `data-id` and `data-state`. Inside: `button.coord-row` with `aria-expanded` and `aria-controls`, `.coord-repo`, `.coord-task`, `.coord-status`, `svg.stage-track` with an `aria-label` such as `进度：第 2 / 3 阶段`, and `.detail-sheet` with `hidden` |
| Open | `a` with the text `打开 Coordinator` and the validated `href` |
| Copy | `button.text-action` with the text `复制链接` |
| Link as text | `.copy-fallback`, shown after a failed copy |
| PR link | `a.detail-pr` in the sheet, only for a URL that `safeLink` accepts |

Texts: `已复制链接` in `toast` after a successful copy. `只读视图 · HH:MM 已同步` in `syncText` after a good response. `未能更新，显示的是上次读取的内容` in `syncText` after a failed or `unavailable` response that follows a good one. `partialNotice` holds the notices and is hidden without any.

A state `unknown` is shown with the quiet pip and never inside the idle fold.
