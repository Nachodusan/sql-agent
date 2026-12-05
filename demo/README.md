# Demo recording

`demo.tape` is a [VHS](https://github.com/charmbracelet/vhs) script that asks
the agent the question behind the README's headline failure — the top five
customers by net spend — against the bundled sample database, and records the
trace it prints.

```bash
brew install vhs
PATH="$PWD/.venv/bin:$PATH" vhs demo/demo.tape
```

Run it from the repository root. It needs `OPENAI_API_KEY` in your `.env`,
because it makes one real model call (about a quarter of a cent on
DeepSeek-V3). It writes `demo/demo.gif`.

Then uncomment the image line near the top of the main `README.md`, which
already points at `demo/demo.gif` on `main`, and commit both.

The tape was written against VHS's documented commands and has not been run:
recording needs an API key. If `Wait+Screen` is not available in your VHS
version, replace the `Hide` / `Wait+Screen` / `Show` block with a fixed
`Sleep 90s`.
