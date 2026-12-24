#!/usr/bin/env python3
"""Write a small synthetic corpus and question set for trying the harness.

Everything here is invented: a fictional team building "Lantern", a self-hosted photo library. The corpus mixes
decision records, chat threads, issues and design notes, with the features that make retrieval hard on real
project history: exact identifiers, decisions that were later reversed, answers phrased differently from the
question, answers split across documents, and many near-miss distractors.

  make_synthetic.py [OUT_DIR]      default: data/synthetic next to this script

Output is deterministic (seeded), so results on it are reproducible.
"""
import json
import random
import sys
from pathlib import Path

DOCS = [
    # --- decision records -------------------------------------------------------------------------
    dict(doc_id="adr-001", source="adr", title="ADR 001: Store thumbnails in SQLite", timestamp="2026-01-12",
         text="""Status: superseded by ADR 007.

Context: Lantern generates three thumbnail sizes for every photo (160, 640 and 1280 pixels on the long edge). The first prototype wrote them as files next to the originals, which tripled the inode count and made backups slow.

Decision: store thumbnails as BLOBs in a separate SQLite database, thumbs.db, keyed by photo id and size. WAL mode, page size 16384.

Consequences: one file to back up; reads go through the same connection pool as metadata. Large libraries will grow thumbs.db past 50 GB, which we accept for now."""),
    dict(doc_id="adr-007", source="adr", title="ADR 007: Move thumbnails to a content-addressed directory", timestamp="2026-04-03",
         text="""Status: accepted. Supersedes ADR 001.

Context: thumbs.db reached 71 GB on the largest beta library and VACUUM took over two hours, blocking writes. Incremental backup tools also re-uploaded the whole file after every import.

Decision: write each thumbnail to cache/thumbs/<first two hex chars>/<sha256 of the original>-<size>.webp. The metadata database keeps only the hash. Thumbnails become disposable: deleting the directory just triggers regeneration.

Consequences: backups skip cache/ entirely. Regeneration of a 100k-photo library takes about 40 minutes on a 4-core machine."""),
    dict(doc_id="adr-003", source="adr", title="ADR 003: Face clustering threshold", timestamp="2026-02-02",
         text="""Status: superseded by ADR 009.

Decision: cluster face embeddings with HDBSCAN, min_cluster_size 5, and merge clusters whose centroids have cosine similarity above 0.62.

Rationale: 0.62 gave the best F1 on our 2,400-face labelled sample (0.81)."""),
    dict(doc_id="adr-009", source="adr", title="ADR 009: Raise the face merge threshold", timestamp="2026-05-19",
         text="""Status: accepted. Supersedes ADR 003.

Users reported siblings and parents being merged into one person. On the expanded 9,100-face sample, 0.62 merged 4.1% of distinct people. We raise the merge threshold to 0.71, which cuts wrong merges to 0.9% at the cost of more unnamed clusters (the user can merge those by hand).

min_cluster_size stays at 5."""),
    dict(doc_id="adr-004", source="adr", title="ADR 004: Background jobs run in-process", timestamp="2026-02-20",
         text="""Status: accepted.

We will not add Redis or a separate worker. Import, thumbnailing and face detection run in a bounded in-process queue (asyncio, default concurrency 2, setting LANTERN_JOB_CONCURRENCY). Jobs are persisted in the jobs table so a restart resumes them.

Reason: self-hosters run Lantern on a single small machine; another service doubles the support burden."""),
    dict(doc_id="adr-005", source="adr", title="ADR 005: Authentication", timestamp="2026-03-01",
         text="""Status: accepted.

Local accounts with Argon2id password hashes (m=64 MiB, t=3, p=1). Sessions are opaque 256-bit tokens in an HttpOnly cookie named lantern_session, valid 30 days, rotated on every login. OIDC login is optional and configured with LANTERN_OIDC_ISSUER.

No JWTs: we never need stateless verification and revocation must be instant."""),
    # --- issues -----------------------------------------------------------------------------------
    dict(doc_id="issue-212", source="issue", title="Issue 212: Import stalls on HEIC files from iOS 18", timestamp="2026-03-14",
         text="""Reporter: importing a 3,000-photo iPhone export stops at about 40% with no error.

Triage: the libheif build in the container image is 1.16, which cannot decode the new HEIC tile layout. The worker waits forever on a decode future that never resolves.

Fix: bump libheif to 1.18.2 in the Dockerfile and add a 120-second per-file decode timeout, after which the file is marked failed and the import continues. Closed by PR 230."""),
    dict(doc_id="issue-245", source="issue", title="Issue 245: Map view shows photos in the ocean", timestamp="2026-04-11",
         text="""Some photos appear off the coast of Africa at 0,0.

Cause: cameras that write a GPS block with no fix store latitude and longitude as 0. We treated that as a real position.

Fix: treat exactly (0, 0) as missing, and also ignore positions with GPSStatus 'V' (void). Existing rows are corrected by migration 0019."""),
    dict(doc_id="issue-260", source="issue", title="Issue 260: Search is slow on large libraries", timestamp="2026-05-02",
         text="""Free-text search over captions and file names takes 2-3 seconds on a 250k-photo library because it uses LIKE '%term%'.

Plan: add an FTS5 table photo_text(caption, filename, album) with the unicode61 tokenizer and remove_diacritics 2, kept in sync by triggers. Expected latency under 50 ms.

Follow-up: semantic search (CLIP embeddings) is tracked separately in issue 271 and is not part of this fix."""),
    dict(doc_id="issue-271", source="issue", title="Issue 271: Semantic photo search", timestamp="2026-05-09",
         text="""Proposal: let users search 'dog on a beach at sunset' without captions.

Embed every thumbnail (640 px) with an open CLIP model and store vectors in SQLite; brute-force cosine is fast enough up to about 500k photos on a modern CPU. Combine with the FTS5 results by reciprocal rank fusion so file names and captions still win when they match exactly.

Model choice is open; it must run on CPU in under 150 ms per image."""),
    # --- chat threads (long, multi-topic, so the answer sits in a later chunk) ----------------------
    dict(doc_id="chat-0318", source="chat", title="Team chat: release planning", timestamp="2026-03-18",
         text="""mara: Can we cut 0.4 on Thursday?

devin: Not with the HEIC fix still open. 212 blocks half the iPhone users.

mara: Fair. What else is in 0.4?

devin: Album sharing links, the new import progress bar, and the jobs table so restarts resume.

priya: The sharing links need an expiry. I'd default to 14 days and let the owner pick never.

mara: 14 days is fine. Links are random 22-character base62 ids, right?

priya: Yes, 131 bits. No sequential ids anywhere public.

devin: One more thing on release mechanics. We publish images to registry.example.com/lantern/server with three tags: the exact version, the minor (0.4), and latest. The minor tag moves on every patch release.

mara: And the changelog?

devin: Generated from PR labels by the release workflow. Anything without a label lands under 'Other'.

priya: Then let's slip to Tuesday the 24th and ship with 212 fixed.

mara: Agreed, 0.4 on the 24th."""),
    dict(doc_id="chat-0422", source="chat", title="Team chat: storage and backups", timestamp="2026-04-22",
         text="""ana: Since ADR 007, what exactly should a backup include?

devin: The originals directory, lantern.db and config.toml. Not cache/. Thumbnails and the face crops regenerate.

ana: And how do people take a consistent copy of lantern.db while the server runs?

devin: Use the built-in command: lantern backup --to /path. It runs SQLite's online backup API, so the copy is consistent without stopping the server. Copying the file with cp while it is in WAL mode can give you a torn copy.

ana: Restore?

devin: Stop the server, put lantern.db back, start it. Migrations run forward automatically; we never run them backward.

ana: What about people on ZFS snapshots?

devin: Snapshots are fine as long as the WAL file is in the same snapshot. Same dataset, same snapshot, done.

priya: I'll add all of that to the docs page."""),
    dict(doc_id="chat-0601", source="chat", title="Team chat: memory use on Raspberry Pi", timestamp="2026-06-01",
         text="""tomas: On a Pi 5 with 4 GB, face detection gets the process OOM-killed during big imports.

devin: Detection runs at concurrency 2 by default. Each worker holds the RetinaFace model and a full-size decoded image. A 48-megapixel image is about 190 MB decoded.

tomas: So two of those plus the model and we're near 1 GB just there.

devin: Right. Two changes: decode at most 4096 px on the long edge for detection, and on machines with under 6 GB of RAM default LANTERN_JOB_CONCURRENCY to 1.

tomas: Peak RSS after the change on my Pi: 610 MB during a 12k-photo import.

ana: Put the RAM threshold in the docs, people will ask."""),
    # --- design docs ------------------------------------------------------------------------------
    dict(doc_id="doc-config", source="docs", title="Configuration reference", timestamp="2026-05-30",
         text="""Lantern reads config.toml from the data directory, then environment variables, which take precedence.

listen = "127.0.0.1:2342". The default port is 2342. Put a reverse proxy in front for TLS.

LANTERN_JOB_CONCURRENCY: number of background jobs that run at once. Default 2, or 1 on machines with less than 6 GB of RAM.

LANTERN_OIDC_ISSUER: enables OIDC login when set.

LANTERN_THUMB_QUALITY: WebP quality for thumbnails, default 82.

LANTERN_TRASH_DAYS: how long deleted photos stay in the trash before they are removed for good. Default 30."""),
    dict(doc_id="doc-api", source="docs", title="HTTP API overview", timestamp="2026-05-30",
         text="""All endpoints live under /api/v1 and accept the lantern_session cookie or a personal access token in the Authorization header (Bearer). Tokens are created in Settings and can be limited to read-only.

Pagination is cursor-based: responses include next_cursor, and clients pass it back as ?cursor=. Page size defaults to 100 and is capped at 500.

Rate limits: 600 requests per minute per token; uploads are not rate-limited but are capped at 4 GB per file."""),
    dict(doc_id="doc-dedup", source="docs", title="Design note: duplicate detection", timestamp="2026-06-15",
         text="""Exact duplicates are found by SHA-256 of the original file and are never imported twice.

Near-duplicates (bursts, edited copies, re-encoded exports) use a 64-bit perceptual hash (dHash on a 9x8 grayscale thumbnail). Two photos are grouped when their Hamming distance is 6 or less and they were taken within 10 minutes of each other. The time window stops unrelated photos of the same wall or sky from being grouped.

Grouped photos are shown as a stack; nothing is deleted automatically."""),
]

# Distractor documents: plausible project chatter that shares vocabulary with the questions.
DISTRACTOR_TOPICS = [
    ("thumbnail", "thumbnail sizes", "the grid view looks blurry on 4K screens; maybe add a 2048 size later"),
    ("face", "face recognition", "people asked whether faces are uploaded anywhere; they are not, all models run locally"),
    ("backup", "backups", "someone asked whether we support S3 as a backup target; not planned"),
    ("search", "search", "the search box should remember the last ten queries per user"),
    ("import", "import", "Google Takeout imports need the JSON sidecars matched to the photos by title"),
    ("memory", "memory usage", "the web client leaks memory when scrolling through 50k photos; virtualize the grid"),
    ("release", "release cadence", "maybe monthly releases instead of whenever things are ready"),
    ("config", "configuration", "should config.toml support includes? probably not"),
    ("map", "map tiles", "self-hosted map tiles would avoid calling a third-party tile server"),
    ("sharing", "sharing", "album links could support a password in addition to expiry"),
]


def distractors(rng):
    people = ["mara", "devin", "priya", "ana", "tomas"]
    out = []
    for i in range(40):
        key, topic, line = DISTRACTOR_TOPICS[i % len(DISTRACTOR_TOPICS)]
        a, b = rng.sample(people, 2)
        month = 1 + (i % 6)
        body = [f"{a}: quick thought on {topic}: {line}.",
                f"{b}: noted. Let's not decide now; open an issue if it keeps coming up.",
                f"{a}: will do. Unrelated, the CI run on main took {rng.randint(6, 19)} minutes today.",
                f"{b}: the {key} tests are flaky again, I'll look after lunch."]
        out.append(dict(doc_id=f"chat-misc-{i:02d}", source="chat", title=f"Team chat: {topic}",
                        timestamp=f"2026-{month:02d}-{1 + (i * 3) % 27:02d}", text="\n\n".join(body)))
    return out


# relevant: doc_id -> grade (2 answers the question, 1 supports it). evidence_text: substrings of the answering
# passage, resolved to chunk ids after chunking. current/superseded: for questions about reversed decisions.
QUESTIONS = [
    ("exact_identifier", "What is Lantern's default HTTP port?", {"doc-config": 2}, ["The default port is 2342"]),
    ("exact_identifier", "What does LANTERN_TRASH_DAYS control and what is its default?", {"doc-config": 2}, ["LANTERN_TRASH_DAYS"]),
    ("exact_identifier", "What is the name of the session cookie?", {"adr-005": 2, "doc-api": 1}, ["cookie named lantern_session"]),
    ("exact_identifier", "Which libheif version fixed the HEIC import stall?", {"issue-212": 2}, ["libheif to 1.18.2"]),
    ("exact_identifier", "Which migration corrected photos placed at 0,0?", {"issue-245": 2}, ["migration 0019"]),
    ("exact_identifier", "Which registry and tags are release images published with?", {"chat-0318": 2}, ["registry.example.com/lantern/server"]),
    ("paraphrase", "Why are we not using a separate queue service like Redis for background work?", {"adr-004": 2}, ["another service doubles the support burden"]),
    ("paraphrase", "How do I copy the database safely without shutting the server down?", {"chat-0422": 2}, ["online backup API"]),
    ("paraphrase", "Why did some pictures show up in the middle of the sea on the map?", {"issue-245": 2}, ["store latitude and longitude as 0"]),
    ("paraphrase", "How are burst shots and edited copies grouped together?", {"doc-dedup": 2}, ["Hamming distance is 6 or less"]),
    ("paraphrase", "Why did the server get killed on a small single-board computer during imports?", {"chat-0601": 2}, ["about 190 MB decoded"]),
    ("paraphrase", "Why don't we use JWTs for login sessions?", {"adr-005": 2}, ["revocation must be instant"]),
    ("paraphrase", "How long do shared album links stay valid by default?", {"chat-0318": 2}, ["default to 14 days"]),
    ("superseded_decision", "Where are thumbnails stored?", {"adr-007": 2, "adr-001": 1, "chat-0422": 1}, ["cache/thumbs/"]),
    ("superseded_decision", "What cosine similarity threshold merges face clusters?", {"adr-009": 2, "adr-003": 1}, ["raise the merge threshold to 0.71"]),
    ("superseded_decision", "What is the default number of concurrent background jobs?", {"doc-config": 2, "chat-0601": 2, "adr-004": 1}, ["Default 2, or 1 on machines"]),
    ("cross_document", "What should a backup include and what can be skipped?", {"chat-0422": 2, "adr-007": 1}, ["The originals directory, lantern.db and config.toml"]),
    ("cross_document", "How will semantic search be combined with keyword search?", {"issue-271": 2, "issue-260": 1}, ["reciprocal rank fusion"]),
    ("cross_document", "What determines how much RAM face detection needs, and what was changed?", {"chat-0601": 2, "doc-config": 1}, ["decode at most 4096 px"]),
    ("temporal", "When was release 0.4 scheduled to ship after the HEIC delay?", {"chat-0318": 2, "issue-212": 1}, ["0.4 on the 24th"]),
    ("temporal", "What was the original face merge threshold before it was changed in May?", {"adr-003": 2, "adr-009": 1}, ["above 0.62"]),
    ("exact_identifier", "What Argon2id parameters are used for password hashes?", {"adr-005": 2}, ["m=64 MiB, t=3, p=1"]),
    ("paraphrase", "How fast should free-text search become after the change from LIKE queries?", {"issue-260": 2}, ["under 50 ms"]),
    ("exact_identifier", "What is the API page size limit?", {"doc-api": 2}, ["capped at 500"]),
]

SUPERSEDED = {
    "Where are thumbnails stored?": (["adr-007"], ["adr-001"]),
    "What cosine similarity threshold merges face clusters?": (["adr-009"], ["adr-003"]),
}


def main(out):
    rng = random.Random(20261207)
    out.mkdir(parents=True, exist_ok=True)
    docs = DOCS + distractors(rng)
    with open(out / "docs.jsonl", "w") as f:
        for d in docs:
            f.write(json.dumps(d) + "\n")
    ids = {d["doc_id"] for d in docs}
    with open(out / "questions.jsonl", "w") as f:
        for i, (cat, query, rel, ev) in enumerate(QUESTIONS, 1):
            assert set(rel) <= ids, rel
            for s in ev:
                assert any(s in d["text"] for d in docs if d["doc_id"] in rel), s
            q = {"qid": f"S{i:03d}", "category": cat, "query": query, "relevant": rel, "evidence_text": ev}
            if query in SUPERSEDED:
                q["current"], q["superseded"] = SUPERSEDED[query]
            f.write(json.dumps(q) + "\n")
    (out / "judgments.jsonl").touch()
    print(f"{len(docs)} documents, {len(QUESTIONS)} questions -> {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "data/synthetic")
