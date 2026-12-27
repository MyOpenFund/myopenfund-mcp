---
name: test-an-idea
description: Test a trading idea on past prices, from a vague sentence to a report - ask what is missing, show what will run, wait for a yes, run, give a short answer. Use for "backtest", "test this strategy", "would it have worked", "open the report". Not for a table of company figures (backtest-panel).
metadata:
  kind: recipe
  version: 0.6.0
---

# Test an idea

**When:** the person has an idea of when to buy or sell and wants to know how it would have done. The error to avoid is a test they did not ask for, or did not understand.

Read `from_idea_to_test.md` in this skill before the first question: it says what to ask, how to turn words into formulas, and shows six examples. `for_llm_clients.md` helps to explain a result. Both also describe a terminal: here, use the four tools below instead.

## Steps

1. **Ask only what is missing**, one question at a time. Often one to three questions are enough, because the defaults settle the rest. If the person says "test it anyway", stop asking.
2. **Prepare.** `backtest_prepare(signal={...}, instruments=['SPY'], idea_id='bollinger-spy', brief={...})`. It runs nothing.
   - Mark every choice that is yours as "default" in `decided`, inside `brief`. Reason: the recap says who chose what, and an unmarked choice is shown as the person's. Never mark what they said: in "above its 20-day average" the 20 days are theirs.
   - `asked_for`, inside `brief`, only when the person said what they want to see. `reason`, only when the person said why it would earn money; the idea itself is not a reason, and the recap would quote it as theirs.
   - When they want to beat something ("beat the S&P 500"), write `benchmark='SPY'` and nothing more: its prices are found for you, and it is compared with, not bought. Add it to `instruments` only if the idea buys it too. When their words leave it open, ask "make money, or beat something?" once, or omit it.
   - For the person's own prices, pass `file` instead of tickers. For an index, take a fund that follows it, and say so.
   - `questions` not empty: ask them, then prepare again. Never replace an instrument, a period or a signal by yourself, because that is another test.
   - `state` "reading_prices": say how far it is, and call `backtest_status(plan_id='prep-...')` later.
   - `warnings` not empty: say them before the recap, because they change how it reads.
3. **Copy `recap` word for word**, every line, its warning first when it has one, down to the question that ends it. Write nothing after that question, and wait. Reason: it is written from what will run, so a line left out or changed describes another test. Its line "Ask for the details to see every setting." is written to the person: copy it too, and give `details` when they do ask.
4. **Run only after a yes to that recap.** `backtest_run(plan_id='...', confirmed=true)`. "Just run it", said before the recap, is not that yes. If they change anything, go back to step 2 with the same `idea_id`. If they say no, stop.
5. **Follow it.** `backtest_status(run_id='...')` until `state` is "completed" or "failed". It waits a little by itself; between two calls, tell the person where it stands. Quitting the application stops the test: say it when it is long.
6. **Copy `text` as it is**, then the number of tries. It is the answer, in order: a warning comes before any figure, because it says why they cannot be trusted as they are, and its sentences say what the figures can and cannot show. "Does it make money?" and "Does it beat ...?" weigh the same: keep each answer under its own question, because a yes to one is easily read as a yes to the other.
7. **The full report**: you may always offer it. When they ask to open it: `backtest_report(run_id='...')`.

## Rules, and why

- **Say a weakness once.** Two sentences on what is weak and what would be better, then follow the person: it is their idea.
- **Never offer another version to improve a result.** Of new tests, offer only what `next` in `answer` offers, in its own words (`plain`). Trying versions until one looks good is how a backtest finds luck. The person may ask for as many as they like: say the number of the try.
- **A new version keeps its `idea_id`**, its period and its prices. Send all the other choices again. A new name would hide the earlier tries.
- **`refresh_data` only when the person asks for newer prices**: it counts as a new try when the prices changed.
- **Never ask for a key in the conversation.** When one is missing, the error names the setting to fill on this server.
- **A refusal says how to fix it.** Correct a formula you wrote and prepare again; ask the person when their own words are in question.

Out of scope: signals read from texts, intraday prices, company accounts in a formula, live trading; say so, offer the closest idea these prices can test, and never present it as theirs.
