# 0011. Topic search embeds sentences at intake with MiniLM on onnxruntime

Status: accepted
Date: 2026-10-19

## Context
A2c asks for a meaning search ("pricing" also finds "cost") with the matches shown before
anything is cut. Before this, the resolver only read scores when no sentence said the word, and
the scores came from `decider.score`, an LLM call per topic instruction (Groq's free tier allows
about 3 calls a minute). So on Clip A "pricing" listed the 6 'pricing' sentences and never the
2 'cost' ones. CLAUDE.md says a new layer needs an ADR, and the obvious library,
sentence-transformers, brings torch with it: about 2 GB more image.

## Decision
Use all-MiniLM-L6-v2 through **onnxruntime + tokenizers**, not sentence-transformers. It's the
same model with the same vectors: we tokenize, run the ONNX graph, mean-pool over the attention
mask and L2-normalise in about 15 lines of `app/media/embed.py`. Intake embeds every sentence once
and stores the vectors in the transcript row (`embeddings`: model name plus id, text and vector per
sentence). A topic instruction embeds only the query and takes the top 10 by cosine similarity
(`shortlist`). The resolver lists those next to the word hits in the existing pick-one question,
so the user sees every match before any cut.

The model is pinned to Hugging Face revision `1110a243` and its sha256 is checked when the image
is built. It's baked into `/models`, so nothing is downloaded at runtime. `EMBEDDER=mock|onnx`
picks the adapter (empty means onnx when the file is present); tests always use the mock.

## Measured
- Image: 1.2 GB before and 1.61 GB after (`docker images`). Inside it, onnxruntime is 68 MB,
  numpy plus its libs 70 MB and tokenizers 12 MB, and the model layer is 91 MB: about 245 MB in
  all. The other ~165 MB came with the rebuilt pip layer (unpinned dependencies were resolved
  again) and was not traced. torch alone would have added about 2 GB.
- Speed (WSL2 laptop CPU): the model loads in 0.56 s, once per worker (`topic_embedder` is
  cached); 8 sentences embed in 0.03 s.
- Fake transcript, query "pricing": the 'pricing' sentences score 0.56–0.67, 'cost is lower than
  rivals' 0.41, and the best unrelated sentence 0.21. For "price" the figures are 0.39–0.51, 0.32
  and 0.12. These numbers set the embed floor in `resolver._topic_order`.

## Alternatives considered
- sentence-transformers: the same model with less code, but torch makes the image about 2 GB larger.
- Keep `decider.score` (LLM): no new dependency, but it's a Groq call per topic instruction, it
  is non-deterministic, and it was never run live (the A2c ledger row says so).
- `decider.yes_no` per candidate: not needed, because the pick-one question already shows the
  matches to the user. If it is added later it must be one batched call, not 10.

## Consequences
- Topic search makes no network call and gives the same scores on every run.
- Videos ingested before this have no `embeddings`. Their first instruction embeds the sentences
  they already have and saves the vectors, with no second speech-to-text call. (Uploading again
  would not help, because a ready video is not ingested twice.) If `EMBEDDER` changes model, the
  stored vectors are replaced the same way, never mixed. Without an embedder (`run_instruction`
  called without one) the decider still scores, as before.
- Vectors are keyed by sentence id and text. If segmentation rules change after intake, stale
  vectors are skipped instead of scoring the wrong words.
- Revisit: a multilingual model if non-English clips arrive, and a "cut all of them" answer.
