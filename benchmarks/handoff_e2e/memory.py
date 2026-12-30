"""Replay the public project transcript, then supply one bounded chat attachment."""

import json
from hashlib import sha256

from reporelay.materials import PinnedContext
from reporelay.privacy import encode, require_safe
from reporelay.project import Project
from reporelay.ranking import LocalRanker

LIMIT = 4
BUDGET = 1250
GROUP = "handoff"
_FIELDS = ("key", "text", "requires", "excludes", "heading", "active")


def _digest(events):
    return sha256(encode([[e[k] for k in _FIELDS] for e in events]).encode()).hexdigest()


def _anchor(project, event):
    if event["heading"] is None:
        return None
    proof = project.evidence.preview("RULES.md", heading=[event["heading"]])
    # Fixtures have a single statement per heading. Reject even a sentence
    # containing the quoted text if its meaning has been changed by a prefix.
    body = proof["preview"].split("\n")[-(proof["end"] - proof["line"] + 1) :]
    if event["text"].strip() != "\n".join(body[1:]).strip():
        raise ValueError("Transcript disagrees with RULES.md")
    return proof["token"]


def seed(project: Project, events: list[dict]) -> None:
    """Store facts in the episode's private Notebook, appending only unseen events.

    The cursor holds no bodies. A changed prefix or unexpected database is a broken
    fixture, never a reason to start silently from an empty second session.
    """
    require_safe([[e[k] for k in _FIELDS] for e in events])
    book = project.book
    cursor = project.folder / "transcript.json"
    revisions = {row["key"]: row["rev"] for row in book.list_current()}
    start = 0
    if cursor.exists():
        start, digest, saved = json.loads(cursor.read_text(encoding="utf-8"))
        if start > len(events) or digest != _digest(events[:start]) or saved != revisions:
            raise ValueError("Episode transcript or ledger changed")
    elif revisions:
        raise ValueError("Unexpected ledger before first session")

    latest = {event["key"]: i for i, event in enumerate(events)}
    live = {event["key"]: event["active"] for event in events[:start]}
    for i in range(start, len(events)):
        event = events[i]
        key = event["key"]
        expected = revisions.get(key, 0)
        if event["active"]:
            # Never bind a superseded statement to today's edition of the file.
            token = _anchor(project, event) if latest[key] == i else None
            revisions[key] = book.put(key, event["text"], expected=expected, evidence=token)
        elif live.get(key):
            revisions[key] = book.drop(key, expected=expected)
        live[key] = event["active"]
    cursor.write_text(encode([len(events), _digest(events), revisions]), encoding="utf-8")


def _bind(book, current, facts):
    """Only declarations on the visible heads can authorize a current edge."""
    wanted = set()
    for key, event in current.items():
        for other in event["requires"]:
            if other not in current:
                raise ValueError("Required fact absent from current transcript")
            wanted.add((key, other, "requires"))
        for other in event["excludes"]:
            if other in current:
                wanted.add((*sorted((key, other)), "excludes"))

    edges = {(e["left"], e["right"], e["kind"]): e for e in book.edges()}
    for (left, right, kind), edge in edges.items():
        if edge["active"] and (left, right, kind) not in wanted:
            book.connect(left, right, kind=kind, active=False, expected=edge["rev"])
    for left, right, kind in sorted(wanted):
        edge = edges.get((left, right, kind), {})
        if edge.get("active") and (
            kind == "excludes"
            or (edge["left_rev"], edge["right_rev"]) == (facts[left]["rev"], facts[right]["rev"])
        ):
            continue
        book.connect(left, right, kind=kind, expected=edge.get("rev", 0))


def _flat(encoder, query, facts, current, sequence):
    # Match Notebook._rank's exact document format and batch order. rank_many
    # would add BM25 and RRF, so use only the normalized-vector stage here.
    docs = {k: k + "\n" + row["text"] for k, row in facts.items()}
    ranked = encoder._local(encoder._encode([query], query=True), docs)[0] if docs else []
    selected = {}
    for key in ranked:
        heading = current[key]["heading"]
        record = dict(
            seq=sequence[key],
            rev=facts[key]["rev"],
            source="RULES.md#" + heading if heading else "project log",
            text=facts[key]["text"],
        )
        proposal = selected | {key: record}
        if len(encode({"prerequisite_reports": proposal})) <= BUDGET:
            selected = proposal
        if len(selected) == LIMIT:
            break
    return selected or None, ranked


def _hybrid(project, encoder, query):
    book = project.book
    ranked = []
    snapshot = None

    def rank(question, docs):
        nonlocal snapshot
        if snapshot is None:
            snapshot = docs
            ranked.extend(encoder(question, docs))
        elif snapshot != docs:
            raise ValueError("Candidate set changed during budget adjustment")
        return ranked

    previous = book.ranker
    book.ranker = rank
    try:
        expected = book.catalog().get(GROUP, 0)
        budget = BUDGET
        while budget > 0:
            rows = book.search(query, limit=LIMIT, budget=budget)
            if not rows:
                break
            # Notebook counts plain text. Charge the actual JSON wrapper, escaped
            # text, keys and versions too. Retry admission without splitting bundles.
            keys = [row["key"] for row in reversed(rows)]
            preview = book.prepare(keys)
            facts = {r["key"]: [r["rev"], r["expires"], r["text"]] for r in rows}
            if preview["members"] != {k: v[0] for k, v in facts.items()}:
                raise ValueError("Search and preview disagree")
            draft = {
                "versions": {GROUP: expected + 1},
                "members": {GROUP: list(preview["members"])},
                "facts": facts,
            }
            if len(encode({"handoff": draft})) > BUDGET:
                budget = sum(len(row["text"]) for row in rows) - 1
                continue
            version = book.publish(GROUP, keys, token=preview["token"], expected=expected)
            pinned = PinnedContext(project, {GROUP: version})
            if pinned.material() != draft:
                raise ValueError("Published handoff differs from preview")
            return pinned, ranked
        return None, ranked
    finally:
        book.ranker = previous


def prepare(
    project: Project, arm: str, query: str, events: list[dict], encoder: LocalRanker | None
) -> tuple[PinnedContext | None, dict | None, dict]:
    """Return Assistant(pinned=...), chat(inputs=...) and a body-free trace."""
    if arm not in ("A", "B", "C"):
        raise ValueError("Unknown arm")
    pinned = inputs = None
    facts, ranked, selected = {}, [], []
    body = ""
    if arm != "A":
        if encoder is None or not query.strip():
            raise ValueError("B and C require a local encoder and a nonempty query")
        sequence = {e["key"]: i for i, e in enumerate(events, 1)}
        current = {key: events[i - 1] for key, i in sequence.items() if events[i - 1]["active"]}
        with project.evidence.batch():
            seed(project, events)
            facts = {r["key"]: r for r in project.book.list_current() if r["status"] == "ok"}
            if facts.keys() != current.keys() or any(
                facts[k]["text"] != e["text"] or facts[k]["evidence"] != _anchor(project, e)
                for k, e in current.items()
            ):
                raise ValueError("Unavailable or mismatched current facts")
            if arm == "B":
                inputs, ranked = _flat(encoder, query, facts, current, sequence)
                if inputs:
                    selected = list(inputs)
                    body = encode({"prerequisite_reports": inputs})
            else:
                _bind(project.book, current, facts)
                pinned, ranked = _hybrid(project, encoder, query)
                if pinned:
                    selected = list(pinned.material()["facts"])
                    body = encode({"handoff": pinned.material()})

    if len(selected) > LIMIT or len(body) > BUDGET:
        raise ValueError("Memory budget exceeded")
    return (
        pinned,
        inputs,
        dict(
            arm=arm,
            ranked=ranked,
            selected=selected,
            versions={k: facts[k]["rev"] for k in selected},
            sources={
                k: sha256(facts[k]["evidence"].encode()).hexdigest()
                for k in selected
                if facts[k]["evidence"]
            },
            chars=len(body),
            bytes=len(body.encode()),
            text_chars=sum(len(facts[k]["text"]) for k in selected),
            missing=arm != "A" and not selected,
        ),
    )
