# Code search evaluation (2026-11-29)

72 hand-labelled questions over 3 repositories (`eval/datasets/retrieval.json`). Embeddings: `all-MiniLM-L6-v2`, reranker: `Xenova/ms-marco-MiniLM-L-6-v2` reading 1000 characters per chunk, candidates reranked: 30.

The learned ranker is tested with leave-one-repository-out cross-validation: each repository is scored by a model trained only on the other repositories.

Method names match `SEARCH_RANKER`: `rrf` = hybrid only, `rerank` = HuggingFace cross-encoder, `ltr` = learned ranker, `ltr_ce` = learned ranker with cross-encoder features.

## all (72 questions)

| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |
|---|---|---|---|---|
| Hybrid (BM25 + vectors, RRF) | 39% | 65% | 78% | 0.555 |
| + HuggingFace cross-encoder | 42% | 68% | 81% | 0.559 |
| Learned ranker (ML, cross-validated) - default | 67% | 81% | 85% | 0.746 |
| Learned ranker + cross-encoder features (ML, cross-validated) | 60% | 82% | 83% | 0.712 |

Correct chunk among the candidates at all: 93%

## VSM 1 (23 questions)

| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |
|---|---|---|---|---|
| Hybrid (BM25 + vectors, RRF) | 43% | 65% | 70% | 0.573 |
| + HuggingFace cross-encoder | 35% | 52% | 65% | 0.465 |
| Learned ranker (ML, cross-validated) - default | 70% | 74% | 74% | 0.732 |
| Learned ranker + cross-encoder features (ML, cross-validated) | 57% | 74% | 74% | 0.657 |

Correct chunk among the candidates at all: 83%

## click (40 questions)

| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |
|---|---|---|---|---|
| Hybrid (BM25 + vectors, RRF) | 28% | 62% | 80% | 0.485 |
| + HuggingFace cross-encoder | 35% | 70% | 85% | 0.531 |
| Learned ranker (ML, cross-validated) - default | 57% | 80% | 88% | 0.697 |
| Learned ranker + cross-encoder features (ML, cross-validated) | 52% | 82% | 85% | 0.679 |

Correct chunk among the candidates at all: 98%

## demo-buggy-shop (9 questions)

| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |
|---|---|---|---|---|
| Hybrid (BM25 + vectors, RRF) | 78% | 78% | 89% | 0.824 |
| + HuggingFace cross-encoder | 89% | 100% | 100% | 0.926 |
| Learned ranker (ML, cross-validated) - default | 100% | 100% | 100% | 1.000 |
| Learned ranker + cross-encoder features (ML, cross-validated) | 100% | 100% | 100% | 1.000 |

Correct chunk among the candidates at all: 100%

## style: natural (64 questions)

| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |
|---|---|---|---|---|
| Hybrid (BM25 + vectors, RRF) | 38% | 66% | 77% | 0.547 |
| + HuggingFace cross-encoder | 36% | 64% | 78% | 0.512 |
| Learned ranker (ML, cross-validated) - default | 64% | 78% | 83% | 0.722 |
| Learned ranker + cross-encoder features (ML, cross-validated) | 55% | 80% | 81% | 0.676 |

Correct chunk among the candidates at all: 92%

## style: identifier (8 questions)

| Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 |
|---|---|---|---|---|
| Hybrid (BM25 + vectors, RRF) | 50% | 62% | 88% | 0.625 |
| + HuggingFace cross-encoder | 88% | 100% | 100% | 0.938 |
| Learned ranker (ML, cross-validated) - default | 88% | 100% | 100% | 0.938 |
| Learned ranker + cross-encoder features (ML, cross-validated) | 100% | 100% | 100% | 1.000 |

Correct chunk among the candidates at all: 100%

## Speed (median per question, CPU)

- hybrid search: 26 ms
- cross-encoder on 30 candidates: 4415 ms

## Questions the learned ranker still misses in the top 5

- click: "open the user's text editor so they can write a message" (first correct at rank 14)
- click: "run a command in tests and capture its output and exit code" (first correct at rank 24)
- click: "create a temporary working directory for a test and change into it" (first correct at rank 17)
- click: "how a group finds which subcommand to run from the arguments" (first correct at not in candidates)
- click: "read a single key press from the keyboard" (first correct at rank 11)
- VSM 1: "which pages need the user to be logged in" (first correct at not in candidates)
- VSM 1: "send the vehicle back to the customer after the service" (first correct at not in candidates)
- VSM 1: "list all the cars that belong to one customer" (first correct at rank 6)
- VSM 1: "how many of each item were used in a service" (first correct at not in candidates)
- VSM 1: "change the price of a service item" (first correct at rank 6)
- VSM 1: "what fields does a customer have" (first correct at not in candidates)
