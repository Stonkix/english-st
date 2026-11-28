# Issue tracker

Issues and specs live in [GitHub Issues for `Stonkix/english-st`](https://github.com/Stonkix/english-st/issues). Use the GitHub connection for supported operations. When using `gh`, target `Stonkix/english-st` explicitly with `--repo Stonkix/english-st` or the corresponding API path.

## Conventions

- Publishing to the tracker means creating a GitHub issue in this repository.
- Fetching a ticket means reading its issue, labels and comments. List open issues by default and add state or label filters as needed.
- Link child tickets with GitHub sub-issues. If the available client cannot create sub-issues, add the child to the parent's task list and write `Part of #<parent>` in the child.
- Record blockers using native GitHub issue dependencies. If the available client cannot create dependencies, write `Blocked by: #<number>, #<number>` in the child. A ticket is unblocked when all its blockers are closed.
- To resolve an issue, post the outcome as a comment and close the issue.

**PRs as a request surface: no.**

## Wayfinding operations

- Keep one map per effort in an issue labelled `wayfinder:map`. Keep its Notes, Decisions-so-far and Fog in the issue body.
- Link each child issue to the map and label it `wayfinder:research`, `wayfinder:prototype`, `wayfinder:grilling` or `wayfinder:task` according to its type.
- Choose the first open child in map order with no open blockers or assignee. Claim it by assigning it to the person doing the work.
- Resolve a child by commenting with the answer and closing it. Add a short summary and the issue link under Decisions-so-far on the map.
