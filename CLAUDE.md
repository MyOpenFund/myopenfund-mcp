# Rules for agents changing this repository

These rules apply to every change: server code, skills and the LLM bench (`tests/llm`). Each one comes from a
mistake measured on this repository; the reason is given so that edge cases can be judged.

1. **Audit the judge before trusting a score.** Before a bench run whose result drives a decision (a release, a
   gate, a skill or tool choice), grade at least 20 answers by hand against the checker and record its
   false-fail and false-pass rates with the results. Above 5 %, fix the checker or move to a rubric-graded LLM
   judge before running the full bench. A checker change is re-checked on a sample in both directions
   (fail → pass and pass → fail). Why: checker misreads were read as model failures four times, and the fixes
   ran almost only towards "pass".
2. **Size every gate for noise.** A spec that sets a gate states, next to it, the chance that it fails by chance
   (one line of binomial maths). Compare arms on pooled pass rates with an interval, not cell by cell on a few
   runs; a difference inside the noise is neither a failure nor a win. Results name their validity limits (for
   example, skills read from `.claude/skills/` rather than served by the MCP server). Why: "with ≥ without" on 6
   runs per arm fails about one time in three when both arms are equal.
3. **Gate changes belong to the maintainer, outside the release PR.** A change of threshold, model set or
   scoring rule is approved by the maintainer first; a PR never carries a ruling that moves its own gate.
4. **Correctness and install before features.** Open review findings on point-in-time correctness or
   installation are closed, or deferred by the maintainer in writing, before a new feature or a new bench round.

Only the maintainer merges.
