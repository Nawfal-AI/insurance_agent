# Engineering Notes

## What broke, and how I debugged it

This project hit more real, unplanned breakage than any other project in
this portfolio: worth documenting honestly rather than smoothing over,
since debugging a moving dependency surface is a real, transferable skill.

1. **`ImportError: cannot import name 'AgentExecutor' from 'langchain.agents'`.**
   The original code used LangChain's older agent-construction API
   (`create_tool_calling_agent` + `AgentExecutor`). LangChain's 1.0 release
   restructured the package: that API was removed from the core
   `langchain` package (a compatibility shim exists in a separate
   `langchain-classic` package, but the forward-looking fix was to rebuild
   the agent using LangGraph's `create_react_agent`, which is the current
   recommended way to construct a tool-calling agent). Fixed by rewriting
   `build_agent()` around `langgraph.prebuilt.create_react_agent` and
   restructuring the result-parsing logic to walk LangGraph's message list
   instead of `AgentExecutor`'s `intermediate_steps`.

2. **Gemini model deprecation, three times in a row.** `gemini-2.0-flash`
   was fully shut down. Its replacement, `gemini-2.5-flash`, then also
   started returning `404 NOT_FOUND` for new API keys, ahead of its own
   officially published October 2026 shutdown date, confirmed by other
   developers hitting the identical issue on Google's own developer forum
   at the same time. This wasn't a one-off; Google's Gemini model lineup
   changed faster than documented multiple times during this project's
   development. Fixed properly (not just patched) by switching to Google's
   `-latest` model alias (`gemini-flash-latest`), which Google documents as
   auto-updating to their current model, the model name is no longer
   hardcoded to a specific version that can be retired out from under the
   code. Also made the model name overridable via `GEMINI_MODEL` in `.env`
   as a second layer of resilience.

3. **`ResponseValidationError` on a working answer.** The agent actually
   produced a correct, well-grounded answer, but the API still returned a
   500 error. Cause: Gemini's response came back as a list of structured
   content blocks (`[{'type': 'text', 'text': '...', 'extras': {...}}]`)
   rather than a plain string, and the FastAPI response model expected a
   plain string. Fixed with a small `_extract_text()` normalizer that
   handles both a plain string and a list-of-blocks response shape, since
   different providers (and different versions of the same provider) don't
   agree on this format.

4. **Exposed API key, twice.** During setup, a real API key ended up pasted
   into chat while debugging a `.env` formatting issue. Both times, the fix
   was immediate key rotation, not just removing it from the file, a
   credential that's been shared anywhere, even accidentally, has to be
   treated as compromised regardless of whether the sharing channel seems
   private.

## A real inefficiency worth noting, not hiding

In the verified run (`results/example_run.json`), the agent called
`search_policy_documents` twice for the same underlying question, rewording
the query the second time rather than accepting the first result outright.
This isn't a bug: the agent is allowed to retry, but it's a genuine
retrieval-efficiency question worth having an opinion on in an interview:
is this the agent correctly being thorough, or the retrieval tool's
similarity search under-serving the first query? I haven't dug into this
further; it's flagged here rather than glossed over.

## Second debugging pass (post-deployment-prep)

A few days after the notes above, I did a focused pass on correctness , 
running real conversations through the UI and checking every claim in the
agent's answers against the actual retrieved tool output, not just whether
it responded without crashing. This surfaced three more real, specific
bugs, plus one instructive round-trip on prompt engineering.

1. **Missing Groq provider branch.** `.env` and `requirements.txt` were
   already set up for Groq (added for its much higher free-tier limit , 
   14,400 req/day vs. Gemini's 20), but `get_llm()` in `agent.py` still
   only handled `anthropic` / `openai` / `google` / `ollama`. Every request
   failed immediately with `Unknown LLM_PROVIDER: groq`. Not a config
   problem: the dispatch function was just never updated when the
   provider was added elsewhere. Fixed by adding the missing branch.

2. **Retrieval returning the wrong clause, traced to what gets embedded.**
   Testing "what is Standard Liability Coverage" kept retrieving the Legal
   Defense clause instead. Root cause: `tools.py` only embedded each
   clause's body text, never its title. The Standard Liability clause's
   body is entirely about exclusions and never contains the words
   "liability" or "standard": while the Legal Defense clause's body
   literally opens with "Legal defense coverage applies to..." So a query
   naming the coverage by name matched the *other* document's body purely
   on word overlap. Fixed by embedding `"{title}: {body}"` instead of body
   alone, and widened retrieval from k=2 to k=3.

3. **Grounding failures took three iterations to actually close, not one.**
   After fixing retrieval, I found the agent still fabricating in three
   distinct ways: (a) inventing numbers for the `calculate` tool that
   weren't in any retrieved clause, (b) attributing one coverage's
   retrieved content to a *different* coverage when both had come up in
   the same conversation, and (c) following a correct "not stated in the
   documents" disclaimer with a guessed answer anyway. Each prompt fix for
   one of these had a side effect on another: tightening "don't answer
   without evidence" first made the agent refuse to answer even when it
   *had* retrieved a relevant clause, because one grounding rule ("keep
   searching if incomplete") and another ("don't repeat non-answers")
   pulled against each other. It took three rounds of testing real
   conversations, not just checking that the code ran, to land on rules
   that didn't trade one failure mode for another. Worth being honest
   about in an interview: prompt-only constraints have a real ceiling here
  : a production version of this would benefit from a verification pass
   that checks each sentence of a draft answer against the actual
   retrieved text before returning it, rather than relying on the system
   prompt to self-police every edge case.

## What I'd do with more time

- Add proper agent-level integration tests (mocking the LLM call) rather
  than only testing tools in isolation without the LLM, right now,
  correctness of the full loop is only verified by the one manual run in
  `results/example_run.json`, not by an automated test suite.
- Investigate the duplicate-retrieval-call pattern above with a larger,
  more varied evaluation set of questions, the way the DPO and
  manipulation-pipeline projects both used a proper eval harness instead of
  a single example.
- Deploy to Cloud Run (see README) and capture that deployment as evidence
  too, not just local `curl` output.

## Honest limitations of this project as a portfolio piece

The agent loop and tool-calling behavior are real and verified, the
transcript in `results/example_run.json` is genuine model output, not
fabricated. The domain data (`documents.py`) is synthetic, invented for
this demo, not real insurance policy text. This demonstrates the ability to
build and debug an agentic AI system through a genuinely messy dependency
surface, not domain expertise in insurance or legal text specifically.


## v2 addendum: what this rebuild changed and what it found (2026-12)

Items this document listed under "What I'd do with more time" are now done:
agent-level tests with a scripted LLM (`tests/test_agent_loop.py`), a golden evaluation set (`evals/golden.jsonl`),
and a deterministic verification pass that checks each answer against the retrieved text (`agent/verifier.py`).

Defects found in v1 during the review (kept here for the same reason as the notes above, honesty over polish):

1. **CI never ran.** The workflow lived in `mlops/github-actions/`; GitHub only runs `.github/workflows/`.
2. **Tests passed vacuously.** `test_ask_returns_structure` accepted HTTP 500, and `test_tools.py` sat outside `tests/`.
3. **Fake metrics.** The MLflow script logged hard-coded `0.91 / 0.87` as if they were evaluation results.
4. **Dashboard showed nothing.** It read a CloudWatch metric (`InsuranceAgent/latency_ms`) the app never emitted.
5. **Calculator DoS.** `eval()` behind a regex still accepted `9**9**7` (≈2 s of CPU on a laptop; each extra exponent
   grows it super-exponentially). Replaced by an AST evaluator with no exponentiation and bounded size.
6. **Documentation claimed things the code didn't do** (non-root container, Secrets Manager use, 30-day log purge,
   config file driving the app). The config file was only read by the MLflow script.
7. **English-only embedding model** (`all-MiniLM-L6-v2`) behind a DE/FR/EN requirement.
8. **Internals leaked** to clients via `HTTPException(detail=str(e))`; wildcard CORS; no auth.
9. **Every request rebuilt the agent**, and retrieval index/model loading happened at import time.

Measured, not assumed (offline lexical baseline, 23 answerable golden questions): hit@1 0.826, hit@3 0.957, MRR 0.891.
Retrieval score thresholds could **not** separate unanswerable from answerable questions with that embedder, so abstention
rests on the LLM + verifier; the agent eval (`python -m evals.run_agent`) measures it with a real model.

## Update 2026-12-10 (v2.1)
- Demo model (`LLM_PROVIDER=demo`) now answers greetings/small talk directly instead of running a pointless retrieval.
- System prompt v2.1 tells real LLMs to do the same.
- UI ledger shows "No matching clause" when retrieval returns nothing (it used to say "Retrieved policy clause").

## Update 2026-12-11 (v2.2): Streamlit front end
Reviewed against the API contract (request/response fields all matched). Defects found by reading the code, fixed:
- 👍/👎 never sent feedback: the buttons only existed during the run that rendered the answer, and a click triggers a
  rerun in which they no longer existed. Now `on_click` callbacks plus per-message state; a rating disables the buttons.
- Every earlier answer lost its sources, warnings, feedback buttons and "how it was produced" panel on the next
  question. All messages are now re-rendered from stored state through one loop.
- History sent to the backend contained UI decorations ("Sources: ...", warning text, error messages, approval
  placeholders) and was not trimmed to the backend limits (50 turns / 4000 chars). `ui_helpers.build_history` sends clean
  text, last 20 turns, 4000 chars each.
- Approvals tab crashed when the backend was unreachable; it now shows an error. Decision result is shown as a toast
  instead of being wiped by the rerun.
- New: "Check approval status" button on a pending answer (calls `GET /v1/runs/{id}`), backend health indicator in the
  sidebar, pure helpers in `frontend/ui_helpers.py` with `tests/test_frontend_helpers.py` (4 tests).
NOT verified: the app has not been executed with Streamlit (not installable in the build sandbox). The helpers are tested;
the page itself needs a first manual run (see README / RUNBOOK).

## Update 2026-12-11 (v2.3): answer wording
- Demo model: answers with the single most relevant sentence found across ALL retrieved clauses (stemmed word overlap),
  not the whole top-ranked clause. "Deadline to file a claim" now finds the claims clause even when retrieval ranks the
  premium clause first. Claim status reads "is currently in review, with a claimed amount of CHF 800.50."
- Streamlit: inline clause ids such as `[policy_004_premium_terms#0]` are shown as footnotes [1] with a Sources list
  (clause title + id). The stored answer keeps the raw ids because the verifier checks them.
- Static page (`static/index.html`) still shows the raw ids.

## Update 2026-12-12 (v2.4)
- Demo model abstains ("The policy documents do not state this.") unless more than half of the question's terms are
  found in a sentence. Before, one shared word ("claim") was enough: "are there any claim for approval?" returned the
  data-protection clause. (Pending approvals are NOT answered through chat; they are in the Approvals tab.)
- Streamlit: caption on the Ask tab pointing supervisors to the Approvals tab.
- Verifier fix (affects real LLMs too): a short, number-free answer starting "The policy documents do not state ..."
  is accepted even when unrelated clauses were retrieved. Before, it demanded a citation and turned correct
  abstentions into the generic "could not produce an answer" fallback. It cannot be used to smuggle facts: any number
  or citation next to it is still checked. Prompt v2.2 asks the model to abstain with exactly that opening.

## Update 2026-12-12 (v2.5)
- `python serve.py` now starts the server (before, it only built the app and exited silently, so the Streamlit UI
  showed "backend not reachable"). `uvicorn` with the `serve:app` target still works and is what Docker uses.

## Update 2026-12-12 (v2.6): readable approval queue
- Approvals tab showed raw JSON per request; now a card per request (action title, requester, time, reason, short
  reference) with the raw JSON under "Technical details". Requests with identical user/tool/arguments are flagged as
  duplicates (comment prefilled "Duplicate request"). User-supplied text is rendered as plain text.
- Not done (design choice left open): the backend still accepts duplicate pending requests; an optional next step is to
  return the existing pending run when the same user re-requests the same action.

## Update 2026-12-12 (v2.7): sign-in in the Streamlit UI
- Cause of "Alice and Bob in one window": the conversation lived in the browser session, not with the API key, so
  changing the key only changed who the NEXT request was made as. Both users' messages stayed on screen.
- Now: sidebar form with a "Sign in" button (Enter also submits). The UI calls the new `GET /v1/me`, shows
  "Signed in as alice (caseworker)", and every sign-in / switch / sign-out starts a fresh conversation. Typing a key
  without pressing the button changes nothing. Chat input is disabled until signed in.
- Approvals tab depends on the role: caseworkers get an explanation, admins see the queue read-only, supervisors can
  decide. A supervisor's own request cannot be approved (button disabled, four-eyes rule; the backend enforces it too).
- Backend: `GET /v1/me` (returns `{"user", "role"}`), covered by `tests/test_api.py::test_me_returns_the_identity_behind_the_key`.
- Verified: script smoke-run against a stubbed `streamlit` module (not-signed-in, sign-in, supervisor render). NOT
  verified: real browser run and the new API test (FastAPI not installable in the build sandbox).

## Update 2026-12-12 (v2.8): conversations are kept per user
- v2.7 cleared the chat on every sign-in/switch, so Alice lost her "waiting for approval" message after Bob approved and
  could not use "Check approval status". Now each user's conversation is saved when they switch or sign out and shown
  again when they sign back in. "Clear conversation" clears only the active user's chat.
- Limit: conversations live in the browser tab's session memory. Reloading the page (F5) or closing the tab loses them.
  The runs themselves are stored by the backend (`GET /v1/runs/{id}` with the owner's key). Optional next step: a
  `GET /v1/runs` list endpoint so the UI can rebuild a user's recent requests after a reload.

## Update 2026-12-12 (v3.0): consolidated release
- Raw JSON never reaches the user: `agent/formatting.py` turns tool-result JSON found in an answer into sentences
  (escalation tickets, claim status, any other object as a short list). Applied in the runner before verification, so
  the API, the static page and Streamlit all benefit. The demo model now words escalation results and rejections as plain
  sentences, and prompt v2.3 tells real models never to paste JSON.
- Corpus files use a plain header (`id`, `title`, `lang`, blank line) instead of dashed front matter, and titles no longer
  contain long dashes. The loader still accepts the dashed layout. Retrieval metrics are unchanged.
- Commands in the docs avoid command line flags: `python serve.py` starts the server, and the evaluations read
  `EVAL_EMBEDDER`, `EVAL_SKIP_NETWORK` and `EVAL_LLM`. `python scripts/trace_view.py failures` lists failed runs.
  The trace tree marks the root cause with `<= ROOT CAUSE`.
- README rewritten for external readers; stale v1 screenshots removed; `.dev_keys.env` added to `.gitignore`.
- Version 3.0.0.
