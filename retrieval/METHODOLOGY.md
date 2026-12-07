# Methodology

How to build a retrieval benchmark on your own material that you can trust, and exactly what this harness
computes. The published run followed these steps; its specifics are in its
[comparison](../published-results/2026-12-07-retrieval-rtx-3060-ti/comparison.md).

## 1. Corpus

**Sources.** Use the material the system will really search: conversations, issues, pull requests, decision
records and documentation. There's no need to balance the sources by percentage. Represent each one well
enough that the questions can draw on it.

**Attribution.** Keep for each document:
- a stable `doc_id` derived from the source reference, not from a counter, so ids survive rebuilds;
- its `source` kind;
- its `timestamp`;
- its project;
- for conversations, who wrote each turn (person, AI assistant or tool).

The chunk header (`source | title | timestamp`) carries the first three into the indexed text. Attribution is
also how questions about "the current decision" can be checked.

**Deduplication.** Exports overlap: the same conversation in two exports, or a document copied into several
repositories. Remove exact duplicates by hashing normalized text. Merge near-duplicates (for example MinHash
over word shingles) and keep the most complete copy. Otherwise one fact shows up as several "relevant" documents,
and recall is understated.

**Redaction.** Before anything leaves the machine that holds the raw data:
1. Run a pattern pass for credentials, keys, tokens, connection strings and personal identifiers.
2. Run a second pass with a secret scanner, such as detect-secrets.
3. Rescan the result.

Store counts only, never the values found. Keep raw material and scan reports out of any repository.

**Versioning.** Freeze each corpus as a version (`corpus/v1`), with a manifest recording counts and the
SHA-256 of each file. To add material later, build `v2` and keep `v1` unchanged. Then run the `v1` questions
against `v2` as a regression check, since stable ids keep their ground truth valid.

## 2. Chunking

All retrievers search the same chunks, so a comparison between them is never a comparison of chunkers. The
built-in chunker:
- packs paragraphs into pieces of at most `max_chars`;
- splits a paragraph that is too long at sentence boundaries;
- hard-cuts only a sentence that is still too long.

Each piece is prefixed with the document header. Characters are used rather than tokens so that every model
sees the same text. Record how many chunks exceed each model's `max_seq`, because those chunks are truncated;
`embed` reports it.

**Long windows** concatenate consecutive chunks of one document up to `max_chars`. They test whether a
long-context embedding model does better when it sees a whole conversation instead of a fragment. A window is
the unit that is retrieved: documents are ranked by their first window, and Evidence@k counts a window that
contains the answering chunk.

## 3. Questions

Write questions the system should answer, in the words a person would use. Before writing a question, find its
answer in the corpus. Then record:
- every document that answers it (grade 2) or supports it (grade 1);
- the answering passage, as `evidence` or `evidence_text`;
- for reversed decisions, the `current` and `superseded` documents.

Cover the ways retrieval fails, and tag each question with a category:

| Category | What it tests |
|---|---|
| exact identifier | Port numbers, config keys, version strings, error messages. Keyword search should win. |
| paraphrase | The question shares few words with the answer. Embeddings should win. |
| superseded decision | A later decision replaced an earlier one, and both are in the corpus. Does the current one rank first? |
| cross-document | The answer needs more than one document. |
| temporal | When something happened, or what was true before a change. |
| hybrid exact | A paraphrased question that contains one exact identifier. |

**Avoid leaking the answer.** Ask about the meaning, not the wording of the answer. A check that pays off:
compute the longest run of words a question shares with its evidence (the published run kept every question
at six words or fewer; the mean was 2.5). Have a second person validate each question against its evidence,
and drop any question whose answer is ambiguous.

About 150 questions give 95% intervals of roughly ±0.03-0.05 on the difference in nDCG@10 between two
retrievers. Fewer than about 50 seldom separates anything.

## 4. Retrievers

**FTS5.** A contentless table (`content=''`, `contentless_delete=1`) with the configured tokenizer. Every word
of the query is double-quoted, so punctuation cannot inject FTS5 syntax. `and` joins the words with spaces,
which is FTS5's implicit AND and a common production default. `or` joins them with `OR`. Results are ordered by
`rank` (bm25). Natural-language questions rarely have every word in one chunk, so `and` often returns nothing.
The `no_results` column shows how often.

**Vectors.**
- Documents are encoded once per model, window and `max_seq`, with the model's document prompt, normalized
  and stored as float32 BLOBs in SQLite.
- Queries use the model's query prompt. A retriever can override it, for example with an instruction written
  for the task.
- Search is exact cosine over every vector.
- Fewer `dims` keeps the leading components and renormalizes them. This is only meaningful for models trained
  for Matryoshka truncation.

**BGE-M3.** One forward pass gives three representations, implemented as in the model's reference code
(FlagEmbedding) and checked against it:
- *dense*: the normalized [CLS] state, searched like any vector index;
- *sparse*: a ReLU-projected weight per token, keeping the largest weight for each vocabulary id and dropping
  special tokens. Score = Σ over shared tokens of query weight × document weight. It is stored in SQLite and
  searched as a sparse matrix, exactly;
- *multi-vector*: a projected, normalized vector per token (without [CLS]). Score = mean over query tokens of
  the best dot product with any document token.

A stored multi-vector index needs one vector per token instead of one per chunk, hundreds of times the dense index. The harness
instead rescores the union of other retrievers' top `depth` chunks, encoding them at query time, and mixes the
three scores with the given weights (the model card's default is 0.4 dense, 0.2 sparse, 0.4 multi-vector). The
per-query encoding cost is reported apart from latency; a production system would store the vectors or
use a smaller candidate set.

**Hybrids.** Reciprocal rank fusion: score(d) = Σ wᵢ / (k + rankᵢ(d)), with k = 60 by default, over each
member's top `top_n`. Fusion needs no score calibration, which is why it is the default. Hybrid latency is the
sum of its members.

## 5. Pooling and judgments

Authored ground truth is incomplete: a retriever can find a relevant document the author never saw. Scoring
that as a miss penalizes the better retriever. The fix is pooling:

1. Run every retriever, then `pool -k 3`. This lists each (question, document) pair that any retriever ranked in
   its top 3 and that has no grade yet.
2. Judge each pair with `pool_view.py`, which shows the question, its answering passage and the candidate's best
   passage. It does not show which retriever found the candidate, so judging stays blind.
3. Record grades in the judgments file. Judgments only add or raise grades; they never lower an authored grade.
4. Run `eval` once, after **all** retrievers have been pooled and judged.

`load_questions` merges the same judgments into the ground truth before any retriever is scored. Every
retriever is therefore scored against identical relevance. A retriever added later must be pooled and judged
too, then every retriever is re-evaluated.

`results.json` also reports nDCG@10, Recall@10 and Hit@5 against the authored ground truth alone. If the two
orderings disagree, read the difference as how much pooling mattered. The pool is shallow (top 3), so a
document that every retriever ranks below 3 stays unjudged; recall is an upper bound, and nDCG is comparable
between retrievers but not across benchmarks.

## 6. Metrics

Metrics are computed per question and averaged. A retriever returns chunks, and documents are ranked by their
best chunk.

| Metric | Definition |
|---|---|
| nDCG@10 | Graded gain 2^g − 1 with a log₂ discount, divided by the ideal ordering of all graded documents. **The primary metric.** |
| MRR@10 | 1 / rank of the first relevant document |
| Hit@1, Hit@5 | A grade-2 document in the top 1 or 5 |
| Recall@5/10/20 | Share of graded-relevant documents in the top k |
| Evidence@5/10 | The answering chunk (or a window containing it) is in the top k units. Finding the right document but the wrong part of a long conversation does not count. |
| Current first | On superseded-decision questions, the current document ranks above the superseded one, or the superseded one is absent |
| No results | Share of questions with an empty result list |

**Paired bootstrap.** Resample the questions with replacement (10,000 times), recompute the mean difference
in nDCG@10 between two retrievers, and report the 2.5th and 97.5th percentiles. A difference whose interval
excludes zero is unlikely to be noise from the choice of questions. It can still be specific to this corpus.

## 7. Performance

| Measure | How |
|---|---|
| Indexing throughput | Encode time for all items at the configured batch size, after loading the model, with CUDA synchronized. Items/s and tokens/s, counting tokens up to `max_seq`. |
| Latency | Per query, single process, warm model: query encoding plus exact search. Reported as p50 and p95. |
| VRAM | `torch.cuda` allocated after loading (weights) and peak during encoding. The CUDA context adds a few hundred MiB on top. |
| RAM | Peak RSS of the indexing and search processes. |
| Storage | Size of the FTS5 index, and of each SQLite vector file. float16 and int8 sizes are projected from the vector count. |

When the GPU is shared with production services:
- cap the process with `vram_fraction`;
- watch free VRAM and the services' health while indexing;
- run models one at a time.

## 8. Limits

- Results hold for the corpus and questions they came from. A different team's history, language or document
  mix can reorder the retrievers.
- Questions written by people who know the corpus favour vocabulary that is in it. The paraphrase category and
  the overlap check reduce this, but do not remove it.
- Exact search makes quality comparable but overstates the latency of very large corpora; an ANN index trades
  some recall for speed.
- Only first-stage retrieval is measured. A reranker or an LLM answering from the retrieved passages is out of
  scope.
