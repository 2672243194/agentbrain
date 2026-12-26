from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from pathlib import Path, PureWindowsPath

from .config import Config
from . import feedback
from .locking import atomic_write
from .models import Lesson
from .profile import Profile
from .redact import redaction_hint, scan as scan_secrets
from .retrieval import _days_since, oneline, search_lessons, tokenize
from .vault import Vault, VaultNotInitialized

_SUMMARY_CHARS = 160
_TOP_K_MAX = 20
_UNSAFE_CASE = re.compile(r'[\\/:*?"<>|\s\x00-\x1f\x7f]+|\.{2,}')
_CASE_ID_MAX = 48  # keeps lesson filenames within Windows path limits on long case ids


def _open_vault(vault: Vault | None) -> Vault:
    return vault if vault is not None else Vault.open(Config.load())


def _clean_case_id(case_id: str) -> str:
    cid = _UNSAFE_CASE.sub("-", (case_id or "").strip())[:_CASE_ID_MAX]
    cid = cid or "misc"
    # The resulting lesson ID must pass the same Windows filename boundary as
    # reads, even on POSIX. A device name before a dot (e.g. CON.notes) is still
    # reserved after appending the lesson suffix.
    if PureWindowsPath(f"{cid}-lesson-01.md").is_reserved():
        cid = ("_" + cid)[:_CASE_ID_MAX]
    return cid


def _normalize_tags(tags) -> tuple[list[str], list[str]]:
    """Dedupe and cap tags; returns (kept, dropped_beyond_cap)."""
    if tags is None:
        return [], []
    if isinstance(tags, str):
        tags = tags.split(",")
    out: list[str] = []
    dropped: list[str] = []
    for t in tags:
        t = " ".join(str(t).split()).strip("#").strip()
        if not t or t in out:
            continue
        if len(out) >= 8:
            dropped.append(t)
        else:
            out.append(t)
    return out, dropped


def _stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _next_proposal_path(v: Vault, kind: str) -> Path:
    v.consolidations_dir.mkdir(parents=True, exist_ok=True)
    stamp = _stamp()
    path = v.consolidations_dir / f"{kind}-{stamp}.md"
    n = 2
    while path.exists():  # same-second runs must not clobber each other
        path = v.consolidations_dir / f"{kind}-{stamp}-{n}.md"
        n += 1
    return path


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


_QUERY_MODES = ("index", "full")


def _query_gist(content: str, query: str) -> str:
    """Select a bounded excerpt containing the query's matching terms."""
    text = " ".join(content.split())
    if len(text) <= _SUMMARY_CHARS:
        return text
    terms = set(tokenize(query))
    width = _SUMMARY_CHARS - 2
    best, best_score = oneline(text, _SUMMARY_CHARS), 0
    for sentence in re.split(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+|\n+", content):
        sentence = " ".join(sentence.split())
        if not sentence:
            continue
        for start in range(0, len(sentence), width // 2):
            if start > 0 and len(sentence) - start < width:
                start = max(0, len(sentence) - width)
            part = sentence[start:start + width]
            matches = terms.intersection(tokenize(part))
            matches.update(t for t in terms if len(t) == 1 and ord(t) > 127 and t in part)
            if len(matches) > best_score:
                best_score = len(matches)
                best = ("…" if start else "") + part + ("…" if start + width < len(sentence) else "")
            if start + width >= len(sentence):
                break
    return best


def _full_lesson(lesson: Lesson, vault: Vault, heading: str) -> list[str]:
    summary = oneline(lesson.source_summary, _SUMMARY_CHARS)
    if summary and summary not in " ".join(lesson.content.split()):
        heading += f" {summary}"
    version = lesson.version
    lines = [heading, f"tags: {', '.join(lesson.tags) or '-'} · path: {vault.relpath(lesson.path)}",
             f"version: {version}" if version else "Feedback version unavailable: review complex lesson metadata."]
    expired = _days_since(lesson.valid_until)
    if expired is not None and expired >= 0:
        lines.append(f"EXPIRED: valid_until {lesson.valid_until}; historical context only, revalidate before use.")
    elif not lesson.verified or lesson.confidence < 0.5:
        lines.append(f"Unverified or low confidence ({lesson.confidence}); validate before use.")
    else:
        age = _days_since(lesson.last_verified_at or lesson.created_at)
        if age is not None and age > 90:
            lines.append(f"STALE: last verified {age} days ago; revalidate before use.")
    lines.extend(["", lesson.content.replace("\r\n", "\n").strip("\r\n"), ""])
    return lines


def memory_query(
    query: str,
    top_k: int = 5,
    mode: str = "index",
    tag: str | None = None,
    vault: Vault | None = None,
) -> str:
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)

    if mode not in _QUERY_MODES:
        mode = "index"
    if not (query or "").strip():
        return "Refused: empty query — pass the task topic or the error keywords."
    lessons = v.lessons()
    tag_name = (tag or "").strip().lstrip("#")
    if tag_name:
        tag_lower = tag_name.lower()
        lessons = [l for l in lessons if any(t.lower() == tag_lower for t in l.tags)]
    ranked = search_lessons(lessons, query)
    hits = ranked[: max(1, min(_TOP_K_MAX, top_k))]
    if not hits:
        if tag_name and not lessons:
            return (
                f"No lessons tagged '{tag_name}'. Retry without the tag filter, or "
                "with broader keywords / the other language before concluding "
                "nothing is stored. If this task produces a reusable lesson, call "
                "memory_ingest when done."
            )
        return (
            "No lessons matched — retry once with broader keywords or the other "
            "language (Chinese ↔ English) before concluding nothing is stored. "
            "If this task produces a reusable lesson, call memory_ingest when done."
        )

    if mode == "full":
        selected = {lesson.lesson_id: lesson for lesson in v.read_and_bump([l.lesson_id for l, _ in hits])}
        lines = [f"{len(selected)} lesson(s) matched (mode=full):", ""]
        for rank, (lesson, _score) in enumerate(hits, 1):
            current = selected.get(lesson.lesson_id)
            if current is None:
                continue
            if current.superseded_by:
                lines.append(f"Superseded: {current.lesson_id} -> {current.superseded_by}; call memory_read for the replacement.")
            else:
                lines.extend(_full_lesson(current, v, f"{rank}. [{current.lesson_id}]"))
        return "\n".join(lines).rstrip("\r\n")

    lines = [f"{len(hits)} lesson(s) matched (mode=index): use memory_read for relevant ids not read this session.", ""]
    for rank, (l, _score) in enumerate(hits, 1):
        meta = f"conf {l.confidence} · used {l.use_count}"
        if l.last_verified_at:
            meta += f" · {l.last_verified_at}"
        lines.append(
            f"{rank}. [{l.lesson_id}] {oneline(l.source_summary, _SUMMARY_CHARS)} ({meta})"
        )
        lines.append(
            f"   tags: {', '.join(l.tags) or '-'} · path: {v.relpath(l.path)}"
        )
        lines.append(f"   gist: {_query_gist(l.content, query)}")
    return "\n".join(lines)


def memory_read(
    lesson_ids: list[str] | str,
    vault: Vault | None = None,
) -> str:
    """Read selected lessons in full and record actual use."""
    return _memory_read_result(lesson_ids, vault)[0]


def _memory_read_result(
    lesson_ids: list[str] | str,
    vault: Vault | None = None,
) -> tuple[str, int]:
    """Return read output and status without reading or counting twice.

    Status is 0 for complete success, 1 for partial success, and 2 for a
    refused request, an unavailable vault, or no lessons found.
    """
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e), 2

    if isinstance(lesson_ids, str):
        lesson_ids = [lesson_ids]
    ids = v._unique_lesson_ids([str(i).strip() for i in lesson_ids if str(i).strip()])
    if not ids:
        return "Refused: no lesson ids supplied.", 2
    if len(ids) > 10:
        return "Refused: at most 10 unique lesson ids per read; split the request into batches.", 2

    found = v.read_and_bump(ids)
    found_paths = {v._lesson_path(lesson.lesson_id) for lesson in found}
    missing = [lesson_id for lesson_id in ids if v._lesson_path(lesson_id) not in found_paths]
    lines: list[str] = []
    for lesson in found:
        if lesson.superseded_by:
            lines.append(f"Superseded: {lesson.lesson_id} -> {lesson.superseded_by}; call memory_read for the replacement.")
            continue
        lines.extend(_full_lesson(lesson, v, f"## [{lesson.lesson_id}]"))
    if missing:
        lines.append(f"Not found: {', '.join(missing)}")
    return "\n".join(lines).rstrip("\r\n"), (2 if not found else 1 if missing else 0)


def memory_stats(vault: Vault | None = None) -> str:
    """Return compact vault utilization statistics."""
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)

    all_lessons = v.lessons(include_superseded=True)
    active = [lesson for lesson in all_lessons if not lesson.superseded_by]
    retired = len(all_lessons) - len(active)
    used = [lesson for lesson in active if lesson.use_count > 0]
    total_reads = sum(lesson.use_count for lesson in active)
    top = sorted(active, key=lambda lesson: (-lesson.use_count, lesson.lesson_id))[:5]
    lines = [
        "Vault utilization:",
        f"- active: {len(active)} · retired: {retired}",
        f"- read at least once: {len(used)} · never read: {len(active) - len(used)}",
        f"- total recorded reads: {total_reads}",
        "- most read:",
    ]
    lines.extend(
        f"  - {lesson.lesson_id}: {lesson.use_count}"
        for lesson in top
        if lesson.use_count > 0
    )
    if not used:
        lines.append("  - none")
    lines.append("Counters are cumulative; they do not establish recent use or adoption.")
    lines.extend(feedback.summary(v))
    return "\n".join(lines)


def memory_feedback(
    task_id: str,
    entries: list[dict] | list[feedback.FeedbackEntry],
    vault: Vault | None = None,
) -> str:
    """Record bounded, deduplicated outcome reports separately from lessons."""
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)
    try:
        return feedback.record(v, task_id, entries)
    except ValueError as e:
        return f"Refused: {e}"


def memory_ingest(
    case_id: str,
    lesson: str,
    tags: list[str] | None = None,
    confidence: float = 0.8,
    source_summary: str | None = None,
    vault: Vault | None = None,
) -> str:
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)
    if not lesson or not lesson.strip():
        return "Refused: empty lesson."
    tags_text = tags if isinstance(tags, str) else " ".join(str(t) for t in (tags or []))
    hits = (
        scan_secrets(lesson)
        + scan_secrets(source_summary or "")
        + scan_secrets(case_id or "")
        + scan_secrets(tags_text)
    )
    if hits:
        return redaction_hint(hits)

    tags, dropped_tags = _normalize_tags(tags)
    case_id = _clean_case_id(case_id)
    confidence = min(1.0, max(0.0, confidence if math.isfinite(confidence) else 0.8))
    summary = (
        oneline(source_summary, 60)
        if (source_summary or "").strip()
        else oneline(lesson, 60)
    )
    with v.locked():  # id allocation + write must be atomic: parallel ingests of
        # the same case would otherwise draw the same lesson_id and overwrite
        lesson_obj = v.new_lesson(
            case_id=case_id,
            source_summary=summary,
            content=lesson.strip("\r\n"),
            tags=tags,
            confidence=confidence,
        )
        all_lessons = v.lessons(include_superseded=True)
        summary_tokens = set(tokenize(lesson_obj.source_summary))
        similar = [
            l.lesson_id
            for l in all_lessons
            if not l.superseded_by and _jaccard(summary_tokens, set(tokenize(l.source_summary))) >= 0.6
        ]
        v._save_locked(lesson_obj, action="ingest", rebuild=False)
        v._rebuild_index_locked([*all_lessons, lesson_obj])
        v._snapshot_locked(f"ingest: {lesson_obj.lesson_id}")
    out = (
        f"Saved {lesson_obj.lesson_id} → {v.relpath(lesson_obj.path)}\n"
        f"tags: {', '.join(tags) or '-'} · confidence {confidence} · index & log updated"
    )
    if similar:
        out += (
            f"\nnote: similar active lesson(s) exist — {', '.join(similar[:3])}"
            " (a merge proposal appears in the next lint run)"
        )
    if dropped_tags:
        out += f"\nnote: tags capped at 8 — dropped: {', '.join(dropped_tags)}"
    if len(lesson) > 4000:
        out += (
            f"\nnote: lesson is {len(lesson)} chars — consider splitting it into "
            "focused lessons so retrieval stays precise"
        )
    return out


def _similar_pre(
    sa: set, ta: set, ca: set, sb: set, tb: set, cb: set
) -> bool:
    if _jaccard(sa, sb) >= 0.6:
        return True
    return _jaccard(ta, tb) >= 0.5 and _jaccard(ca, cb) >= 0.4


def memory_lint(scope: str = "all", vault: Vault | None = None) -> str:
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)

    if scope != "all" and not scope.startswith("tag:"):
        return "Invalid scope — use 'all' or 'tag:<tag>'."
    all_lessons = v.lessons(include_superseded=True)
    lessons = all_lessons
    if scope.startswith("tag:"):
        target = scope[4:].strip().lower()
        lessons = [l for l in all_lessons if any(t.lower() == target for t in l.tags)]
    if not lessons:
        return "No lessons in scope."

    today = dt.date.today()
    findings: list[str] = []
    proposals: list[str] = []
    all_ids = {l.lesson_id for l in all_lessons}  # DANGLING must look beyond scope
    active = [l for l in lessons if not l.superseded_by]
    expired_ids = {
        lesson.lesson_id for lesson in active
        if (expiry := _days_since(lesson.valid_until, today)) is not None and expiry >= 0
    }

    pre = [
        (l, set(tokenize(l.source_summary)), set(l.tags), set(tokenize(l.content)))
        for l in sorted(
            active,
            key=lambda lesson: (
                lesson.lesson_id in expired_ids, -lesson.use_count, lesson.lesson_id,
            ),
        )
    ]
    keepers = []
    for candidate in pre:
        gone, sa, ta, ca = candidate
        for keeper, sb, tb, cb in keepers:
            if not _similar_pre(sa, ta, ca, sb, tb, cb):
                continue
            findings.append(
                f"DUPLICATE {gone.lesson_id} ≈ {keeper.lesson_id} — merge proposal below"
            )
            proposals.append(
                f"### Merge {gone.lesson_id} into {keeper.lesson_id}\n"
                f"- {gone.lesson_id}: {gone.source_summary} (used {gone.use_count})\n"
                f"- {keeper.lesson_id}: {keeper.source_summary} (used {keeper.use_count})\n"
                f"- Review both lessons; merge any unique content from "
                f"{gone.lesson_id} into {keeper.lesson_id} by hand, then run\n"
                f"  `agentbrain apply <this-file>`\n\n"
                f"```agentbrain\nsupersede: {gone.lesson_id} -> {keeper.lesson_id}\n```\n"
            )
            break
        else:
            if gone.lesson_id not in expired_ids:
                keepers.append(candidate)

    for l in lessons:
        retired = bool(l.superseded_by)
        d = _days_since(l.last_verified_at or l.created_at, today)
        if d is not None and d > 90 and not retired:
            findings.append(
                f"STALE {l.lesson_id} (last verified {d} days ago) — "
                f"remedy: agentbrain verify {l.lesson_id}"
            )
        exp = _days_since(l.valid_until, today)
        if l.valid_until and exp is not None and exp >= 0 and not retired:
            findings.append(
                f"EXPIRED {l.lesson_id} (valid_until {l.valid_until}) — "
                "remedy: update valid_until by hand or supersede the lesson"
            )
        if not l.tags and not retired:
            findings.append(f"ORPHAN {l.lesson_id} (no tags) — remedy: add tags in the lesson file")
        if l.confidence < 0.5 and not retired:
            findings.append(
                f"LOWCONF {l.lesson_id} (confidence {l.confidence}) — "
                "remedy: adjust confidence by hand"
            )
        if l.superseded_by and l.superseded_by not in all_ids:
            findings.append(
                f"DANGLING {l.lesson_id} → missing {l.superseded_by} — "
                "remedy: fix superseded_by by hand"
            )
        for kind, _ in scan_secrets(
            "\n".join([l.content, l.source_summary, " ".join(l.tags), l.case_id])
        ):
            findings.append(
                f"SECRET {l.lesson_id} ({kind}) — redact to ${{ENV:VAR}} by hand; "
                "lint never modifies files"
            )

    if not findings:
        return "Lint clean: no duplicates, no stale/expired/orphan/low-confidence lessons."

    findings.sort()
    with v.locked():  # proposal + audit log as one atomic unit
        proposal_path = _next_proposal_path(v, "lint")
        atomic_write(
            proposal_path,
            "# Lint proposal — auto-generated\n\n"
            f"Scope: {scope}\nDate: {dt.date.today()}\n\n## Findings\n\n"
            + "\n".join(f"- {f}" for f in findings)
            + "\n\n## Suggested merges\n\n"
            + "\n".join(proposals or ["- none"])
            + "\n\n> Apply only after human approval.\n",
        )
        v._append_log_locked("lint", f"findings:{len(findings)}")
        v._snapshot_locked(f"lint: proposal ({len(findings)} findings)")
    return "\n".join(
        [f"Lint found {len(findings)} issue(s):", ""]
        + [f"- {f}" for f in findings]
        + [
            "",
            f"Proposal written: {v.relpath(proposal_path)}",
            "Review it, merge content by hand where needed, then run "
            f"`agentbrain apply {v.relpath(proposal_path)}`.",
        ]
    )


def memory_distill(
    window_days: int = 30,
    min_repeat: int = 3,
    vault: Vault | None = None,
) -> str:
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)

    window_days = max(1, window_days)
    min_repeat = max(1, min_repeat)
    today = dt.date.today()
    cutoff = (today - dt.timedelta(days=window_days)).isoformat()
    entries = [
        e for e in v.log_entries()
        if cutoff <= e["date"] <= today.isoformat() and e["action"] == "ingest"
    ]

    case_counts: Counter[str] = Counter()
    tag_counts: Counter[str] = Counter()
    for e in entries:
        obj = e["object"]
        case_id = obj.rsplit("-lesson-", 1)[0] if "-lesson-" in obj else obj
        case_counts[case_id] += 1
        for t in e["tags"]:
            tag_counts[t] += 1

    hot_cases = sorted((c, n) for c, n in case_counts.items() if c and n >= min_repeat)
    hot_tags = sorted((t, n) for t, n in tag_counts.items() if n >= min_repeat)
    if not hot_cases and not hot_tags:
        return (
            f"No recurring patterns in the last {window_days} days "
            f"(threshold: {min_repeat}). Nothing to distill."
        )

    lines = [f"Distill analysis (window {window_days}d, {len(entries)} ingests):", ""]
    sections: list[str] = []
    for c, n in hot_cases:
        lines.append(f"- case `{c}` ingested {n}× in window")
        members = [e["object"] for e in entries if e["object"].rsplit("-lesson-", 1)[0] == c]
        sections.append(
            f"## Case `{c}` — {n} lessons\n\n"
            + "\n".join(f"- {m}" for m in members)
            + "\n\nSuggested: distill these into one playbook lesson; mark members "
            "superseded after approval.\n"
        )
    for t, n in hot_tags:
        lines.append(f"- tag `{t}` appeared {n}× in window")
        sections.append(
            f"## Tag `{t}` — {n} occurrences\n\nSuggested: consolidate recurring "
            f"`{t}` lessons into one distilled lesson after approval.\n"
        )

    with v.locked():  # proposal + audit log as one atomic unit
        proposal_path = _next_proposal_path(v, "distill")
        atomic_write(
            proposal_path,
            "# Distill proposal — auto-generated\n\n"
            f"Window: {window_days} days · threshold: {min_repeat}\n\n"
            + "\n".join(sections),
        )
        v._append_log_locked("distill", f"cases:{len(hot_cases)},tags:{len(hot_tags)}")
        v._snapshot_locked(f"distill: proposal ({len(hot_cases)} cases, {len(hot_tags)} tags)")
    lines += ["", f"Proposal written: {v.relpath(proposal_path)} — human approval required."]
    return "\n".join(lines)


def memory_profile(vault: Vault | None = None) -> str:
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)
    text = Profile(v).read()
    if not text:
        return (
            "Profile is empty. The owner can add Markdown files under "
            "Agent-Profile/Immutable/ (hard rules) and Agent-Profile/Mutable-Hints/ "
            "(soft preferences); agents read them via memory_profile and propose "
            "changes via memory_suggest (_suggestions/ → owner review)."
        )
    return text


def memory_suggest(title: str, change: str, vault: Vault | None = None) -> str:
    try:
        v = _open_vault(vault)
    except VaultNotInitialized as e:
        return str(e)
    if not title or not title.strip():
        return "Refused: empty title."
    if not change or not change.strip():
        return "Refused: empty change."
    hits = scan_secrets(title) + scan_secrets(change)
    if hits:
        return redaction_hint(hits)
    with v.locked():  # suggestion file + audit log + snapshot as one unit
        path = Profile(v).suggest(title, change)
        v._append_log_locked("suggest", v.relpath(path))
        v._snapshot_locked(f"suggest: {title.strip()[:60]}")
    return (
        f"Suggestion saved → {v.relpath(path)}\n"
        "The owner reviews _suggestions/ and applies it manually; "
        "Agent-Profile itself was not modified."
    )
