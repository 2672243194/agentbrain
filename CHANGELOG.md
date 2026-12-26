# Changelog

## 0.7.3 — 2026-12-26

- Match tag filters case-insensitively in `memory_query` and `memory_lint`.
- Omit the trailing separator in `memory_query` index entries when `last_verified_at` is empty.
- Reuse a single `date.today()` lookup across `memory_lint` checks and skip identifier splitting for pure-digit tokens.
- Fix the cross-platform case-sensitivity assertion in `tests/test_maintenance.py` so Linux CI passes cleanly.

## 0.7.2 — 2026-12-02

- Deduplicate lesson IDs in `verify` using host path semantics without redundant file reads, and sanitize `case_id`, `last_verified_at`, and `superseded_by` when rebuilding `Index.md`.
- Preserve full-width trailing context in query excerpts near the end of long sentences, default non-finite `confidence` values safely on ingest, and clamp non-positive `distill` window/repeat bounds.
- Eliminate duplicate `Learnings/` scans during `ingest` and `doctor`, precompute BM25 document norms, and expand the bounded tokenization cache to reduce thrashing on larger vaults.

## 0.7.1 — 2026-11-15

- Preserve Markdown code indentation and trailing spaces through ingest and full reads, and normalize response line endings for Windows clients.
- Return safe MCP parameter-validation errors without echoing submitted values while retaining actionable business refusals.
- Check complete lesson IDs in the index column when reporting Vault health, avoiding false healthy results from similar IDs or summary mentions.

## 0.7.0 — 2026-10-29

- Add batched, version-bound `memory_feedback` reports in separate Markdown files, with task-level deduplication, conflict refusal and credential checks; preserve lesson content, read counters and ranking.
- Include stable content versions in full reads and separate reported outcome totals in `memory_stats`; feedback is not independent verification.
- Guide clients to report evidence after task results, preserving legacy rule/template migration and owner customizations.

## 0.6.3 — 2026-10-03

- Generate desktop MCP launch hints with the current Python executable's absolute path and preserve the caller's isolation mode, including user-site installations.
- Mark refused operations, unavailable Vaults and completely missing reads as MCP tool errors so desktop clients can distinguish failure from success; preserve partial reads and plain-text responses.
- Use the SDK's explicit tool-error type to retain actionable refusal messages with MCP 2.3 while preserving masking for unexpected failures.
- Document the verified DSH desktop profile format, separate desktop and CLI configuration, and explain connection checks and client-dependent memory guidance.

## 0.6.2 — 2026-09-28

- Require complete credential placeholders and recognize quoted assignment keys, including JSON input.
- Stop failed Git staging from committing an incomplete snapshot and reporting success.
- Deduplicate Windows read aliases by filesystem path semantics and allow safe filenames containing consecutive dots.
- Keep tags on one line, encode log delimiters without losing field values, and exclude future entries from distillation windows.
- Report rejected and partially completed CLI operations with nonzero exit codes while retaining plain-text MCP output.
- Clarify that cumulative usage counters do not establish recent use, adoption or time/token savings.

## 0.6.1 — 2026-09-19

- Keep lesson IDs readable after ingest and prevent case-variant IDs from overwriting lessons on Windows.
- Validate complete replacement graphs and all metadata updates before applying proposals; generate unambiguous duplicate-merge proposals.
- Preserve custom YAML fields, comments, BOM, line endings and Markdown when verifying or superseding lessons.
- Honor explicit Vault selection for the MCP server and diagnostics; refuse upgrades outside initialized Vaults and check custom templates under the write lock.
- Align Vault onboarding with selective reads, applicability checks, duplicate checks and host authorization; preserve migration and customized-template protection.
- Clarify client-dependent memory guidance and distinguish read counts from adoption or task outcomes.

## 0.6.0 — 2026-09-07

## Changes

- Add shared MCP server instructions for profile lookup, selective retrieval, applicability checks and verified learning under host authorization rules.
- Preserve client-rule migrations and customized content. MCP 1.3+ supports server instructions; older SDKs retain tools with a clear compatibility notice.
- Improve identifier/CJK retrieval and relevance ranking, reuse bounded tokenization results, and exclude expired or superseded recommendations.
- Return query-matching excerpts and one plain-text MCP payload. Keep explicit reads bounded and avoid repeated full-text content.
- Preserve handwritten Markdown, metadata, comments and line endings when recording reads; handle concurrent reads and malformed input safely.
- Reject credential-shaped profile suggestions and unsafe lesson filenames.

## Behavior and compatibility

- Reading a superseded ID points to its replacement. Expired content remains available by explicit ID with a warning and does not increase usage.
- Requests containing more than 10 unique read IDs are rejected rather than silently truncated.
- Restart the agentbrain MCP service after upgrading. Instructions guide supporting clients; they cannot guarantee that every client invokes tools.
- No new dependencies. SDK 2.0.0 was exercised locally; MCP 1.x compatibility was checked against official source and constructor-contract tests.

## Validation

- Windows / Python 3.10: 299 tests passed.
- Real stdio initialization, no Vault access during initialization, repeat connections, tool interfaces, text-only output and rule migrations verified.
