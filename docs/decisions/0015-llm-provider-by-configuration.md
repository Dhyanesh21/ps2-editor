# 0015. The language-model provider is chosen in `.env` alone

Status: accepted
Date: 2026-10-20

## Context
The brief: "Swappable providers. Put every external AI service behind a small adapter selected by configuration,
and include a mock adapter so tests run with no API keys", and Integration point 6: "All settings, paths, model
names and limits come from environment variables or a config file. No hard-coded paths or keys."
The parser and decider were already behind interfaces (`Parser`, `Decider`) with mocks, but the only real client
was Groq's: its URL was a constant in code, the key was `GROQ_API_KEY`, and `LLM_PROVIDER` accepted `groq` or `mock`.
A key from any other provider could not work. On 2026-10-20 Groq's free daily token cap (200k tokens/day per
model) stopped every live run, and its paid tier could not be bought, which showed the cost of that coupling.

## Decision
Our client already speaks the OpenAI chat-completions API with strict JSON schemas, so it becomes
`OpenAICompatClient` (`GroqClient` stays as an alias) behind a small `ChatClient` protocol, built in ONE place
(`chat_client`) from four settings: `LLM_PROVIDER` (`groq` | `openai_compat` | `mock`), `LLM_BASE_URL`,
`LLM_API_KEY` (falls back to `GROQ_API_KEY`) and `LLM_LICENCE`. `LlmSettings.provider()` is the one selection rule
for the parser, the decider and the manifest. Empty `LLM_PROVIDER`: no key -> mock; key + base URL ->
openai_compat; key only -> groq, so every existing `.env` behaves as before.

## Alternatives considered
- A vendor SDK per provider (openai, anthropic, ...): more dependencies and licences for the same HTTP call, and
  still a code change per provider.
- An LLM gateway service (for example a LiteLLM proxy): one more container to run and secure; the brief asks to
  keep services few (CLAUDE.md: no new services without an ADR saying why), and one URL setting gives the same
  reach for OpenAI-compatible providers.

## Consequences
- Switching to OpenAI, OpenRouter, Together, Fireworks, Cerebras or a local OpenAI-compatible server is a `.env`
  change plus `make up`. A provider with another API is one new `ChatClient` class.
- Strict JSON-schema support differs between providers (our schema is shaped for Groq's strict mode): a new
  provider must be checked once with the recorded instructions before it is trusted.
- The manifest names the configured provider and `LLM_LICENCE`; an undeclared licence is written as "not
  declared", never as Groq's terms.
- `make test` blanks `LLM_API_KEY` as well as the old key names, so no test can reach a paid API.
- Revisit: the parse cache key is the instruction and context only (no provider, model or prompt version), so a
  provider switch replays the old provider's cached parses until the cache is flushed.
