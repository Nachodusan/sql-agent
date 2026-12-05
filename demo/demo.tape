# Records demo/demo.gif with VHS (https://github.com/charmbracelet/vhs).
#
#   brew install vhs
#   PATH="$PWD/.venv/bin:$PATH" vhs demo/demo.tape
#
# Run it from the repository root, so the agent finds your .env.
#
# This calls a real model: one question against whatever SQL_AGENT_MODEL and
# OPENAI_API_KEY your .env names, about a quarter of a cent on DeepSeek-V3. It
# is not recorded in CI and nothing in the test suite runs it.
#
# The agent prints its trace when the run ends, and a run takes 20 to 90
# seconds of model time. Recording is paused while it waits, so the GIF cuts
# from the command to the result instead of showing a minute of blank
# terminal. The latencies in the trace are the real ones.

Output demo/demo.gif

Require sql-agent

Set Shell "bash"
Set FontSize 15
Set Width 1400
Set Height 900
Set Padding 24
Set TypingSpeed 35ms
Set WaitTimeout 180s

# A clean prompt, without whatever the shell printed on start.
Hide
Type "clear"
Enter
Show

Type `sql-agent --demo "Who are the top 5 customers by how much they actually spent? Exclude cancelled orders and subtract any refunds."`
Sleep 800ms
Enter
Sleep 1.5s

# Stop recording until the summary line of the trace is on screen:
#   11 steps · 7 tool calls · 0 recoveries · 84.8s · $0.0027
Hide
Wait+Screen /\d+ tool calls/
Show

# Long enough to read the trace, the answer and the SQL.
Sleep 12s
