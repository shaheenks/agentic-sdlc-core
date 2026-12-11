---
name: vergilius-lookup
description: Search Vergilius, a graph of source code (files, symbols, modules), documentation and Jira issues, with its own tag and source filters, and cite what it finds. Load it when a question is about code structure, where something is implemented, or the issues and documents linked to code, and the user is given Vergilius.
metadata:
  adk_additional_tools: [vergilius_search]
---

# Vergilius lookup

Vergilius is a second knowledge engine beside `knowledge-lookup`: a graph of code (files, symbols, modules), documents
(pages, sections, chunks) and Jira issues, with the links between them. Use it for code-level questions ("where is
the refund retry implemented", "what is `LedgerClient`") and for issues or documents tied to code.

If `vergilius_search` is not among your tools, the user is not given Vergilius here: say so and use
`knowledge-lookup` instead.

## How filtering works: read this first

- **Not access control.** Vergilius's tags and sources only narrow or boost results. Nothing limits what it returns
  to the knowledge sources this user may read with `knowledge_search`, and the user's knowledge tags are not applied.
  Every result comes back with `filtering` saying so.
- **No filter by default.** Without filters a search covers everything Vergilius holds, tagged or not. Add filters
  when the user, the team or the question gives a scope.
- **Tags have a namespace:** `team:<name>`, `project:<name>`, `scope:<name>`, `source:<id>` or `env:<name>`, in
  lowercase, for example `team:payments`, `scope:platform-docs`. A tag without one is refused (`invalid_argument`):
  fix it once, or drop the filter.
- The filters:
  - `tagsAny`: only results with at least one of these tags.
  - `tagsAll`: only results with all of them.
  - `tagsNot`: never results with any of them.
  - `preferTags`: rank results with these tags higher, dropping nothing. Use it for a soft team scope.
  - `untagged`: `include` (the default), `exclude` or `only` results without tags.
  - `sources`: only these Vergilius source IDs (`source_id` of an ingested repository, document set or Jira project).
  - `repo`, `pathPrefix`, `label` (`Symbol`, `File`, `Module`, `Document`, `Section`, `Issue`...): narrower still.
- `applied_scope` in the answer shows which filters Vergilius applied. Report it when you scoped a search, so the user
  knows what was and was not searched.

## The tool

`vergilius_search(query, mode?, domain?, limit?, sources?, tagsAny?, tagsAll?, tagsNot?, preferTags?, untagged?,
label?, repo?, pathPrefix?)`

- `mode`: `hybrid` (the default) for questions in words, `keyword` for exact names (`LedgerClient`, `PAY-123`,
  `retry_policy.py`), `semantic` for meaning only.
- `domain`: `code`, `doc`, `plm` (Jira issues) or `all` (the default).
- Each result has a `nodeId`, its `domain`, `label` and `score`, and `properties`: `Name`, `FilePath` (shown as
  `[<source>] <path>`), `StartLine`, `EndLine`, `Kind`, `Summary` and a `SourceSnippet` when one is available.
  Results do not show their tags: `applied_scope` tells you which filters were used.
- `diagnostic` explains a degraded answer (for example keyword only); mention it when it matters to the answer.

## How to look things up

1. One `vergilius_search`, scoped with `preferTags` (or `sources`) when the team or question names a scope.
2. If the hits are off, switch the mode (`keyword` for names) or the domain once. Use a hard filter (`tagsAny`) only
   when soft ranking still mixes in other scopes.
3. One to three searches usually answer a question. Stop once you can answer.

## Answering

- Answer from the results, briefly, and say they come from Vergilius.
- Cite each fact by its file path and lines (`[source] path:StartLine-EndLine`) or its issue key or document title. A
  result carries no link: never invent one.
- Do not mix Vergilius results into an artifact's `Knowledge tags`: those name the platform's knowledge tags only.
- Say plainly when nothing was found, with the query, mode and filters you used.
