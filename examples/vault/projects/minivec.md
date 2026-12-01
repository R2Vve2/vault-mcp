---
title: minivec
tags: [project, vector-db]
---

# minivec

A vector database written from scratch. Uses [[HNSW]] for approximate nearest neighbour search
and product quantization for compression.

## Status
Benchmarks done: HNSW reaches 0.995 recall@10 at ef=64. Next: write the README.

## Decisions
We chose cosine similarity as the default metric because most embedding models are trained with it.
