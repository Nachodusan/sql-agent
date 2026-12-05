# Demo recording

`demo.gif` is the recording at the top of the main README. `demo.tape` is the
[VHS](https://github.com/charmbracelet/vhs) script that produced it: it asks
the agent the question behind the README's headline failure — the top five
customers by net spend — against the bundled sample database, and records the
trace it prints.

```bash
brew install vhs
PATH="$PWD/.venv/bin:$PATH" vhs demo/demo.tape
```

Run it from the repository root. It needs `OPENAI_API_KEY` in your `.env`,
because it makes one real model call (about a quarter of a cent on
DeepSeek-V3), and it overwrites `demo/demo.gif`.

**Check the answer before you commit a new recording.** This question is one
the agent gets wrong about half the time, and the recording shows whatever it
answered. The committed one shows a wrong answer, and the README says so under
the image. The reference result is:

| | |
|---|---|
| Joaquín Figueroa | 11,104.00 |
| Isabella Lagos | 10,584.00 |
| Paz Cabrera | 8,552.50 |
| Dante Figueroa | 8,082.00 |
| Thiago Rojas | 8,012.00 |

If a new recording gets it right, the caption under the image in the README has
to change with it.
