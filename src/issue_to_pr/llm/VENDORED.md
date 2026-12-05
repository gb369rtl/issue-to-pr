# Vendored copy of agentllm

One interface over Anthropic, OpenAI, Gemini, OpenRouter, a local OpenAI-compatible server (`local:<model>`,
no API cost) and a compatible gateway (`compat:<model>`), plus a scripted model for tests.
Copied from agentllm commit `244e241` (the local-provider merge). Edit it there and re-copy, so every
project stays the same. README.md is agentllm's own, and tests/test_llm_local.py is its tests/test_local.py
with the imports pointed here.

The whole package was copied, not only the files the local provider changed: this copy was from
`ac3a697`, before agentllm's streaming merge, and the new openai_llm.py imports streaming helpers
(`cancelled_response`, `elapsed_ms`) from the newer base.py. prices.json is unchanged.
