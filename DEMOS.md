# Demo script

Everything runs on the Spark: `cd ~/demo && opencode`. Show `nvidia-smi` and the network
indicator once at the start, so the audience knows nothing goes to a cloud model.
Rehearse each demo once on the day; the model is fast but not instant (expect ~40 tok/s and
20-60 s per large step). Start a fresh opencode session per demo (`/new`).

## 1. Polyglot race (subagents + four language servers) — 8-15 min
`/polyglot`
- Four `coder` subagents start in parallel, one per language (Go, Rust, TypeScript, Python).
  Open the subagent views to show them working at the same time.
- Point out the language-server diagnostics being fixed before each coder reports.
- The lead cross-checks all four for identical answers and error handling, then benchmarks them.
- Ends with a comparison table. Talking point: one local model, a team of agents, four stacks.

## 2. Plant twin with anomaly detection (industrial story) — 15-25 min
`/scada-twin`
- Python simulator, Go detector service, TypeScript dashboard built in parallel against an
  interface the lead defines first.
- `browser-qa` opens the dashboard in Chromium, waits for the injected faults and screenshots
  the alarms. Show the screenshots (`~/pilot-logs/playwright/`).
- Variation for the audience: "add a fifth tank and an alarm for pump cavitation" with `/ship`.

## 3. Screenshot to working page (vision) — 5-10 min
Drop a screenshot or a photo of a whiteboard sketch into the opencode prompt, then:
"Build this page in ~/demo/page with Vite + TypeScript, start it, and have browser-qa compare
it with the image. Iterate until it matches."

## 4. Code review and hardening — 5 min
In any repository (one of the demo projects, or a customer sample):
`/review` — the reviewer and tester run in parallel, read-only; then "fix the top three".

## 5. Knowledge base (only with the Obsidian MCP server) — 5 min
`/kb document the plant twin: architecture, the two detectors, how to run it, and the decision
to use z-score detection instead of a trained model`
- `kb-scribe` searches the vault first, writes in the right layer with the house writing
  standard, adds a decision record and a log entry. Open the notes in Obsidian live.

## 6. Research with citations (self-hosted search) — 3-5 min
"Ask `researcher`: which vLLM flags control speculative decoding with MTP, and since which
version? Cite the pages." It searches through the Spark's own SearXNG, opens the release notes and
docs (in the browser when a page needs JavaScript) and answers with URLs. Point out that no search
vendor account or key is involved.

For a bigger question, ask the lead to use the `deep-research` skill: it plans, keeps an evidence
ledger in `research/`, verifies each claim and writes a cited report.

## 7. The same team in dsh (optional, phase 55) — 5 min
Open the dsh web UI (`ssh -L 3080:127.0.0.1:3080 <spark>`, then http://127.0.0.1:3080). The default
preset is `lead`; run the `polyglot` skill, and open the subagent views. Same model, same roles,
another harness.

## 8. The operator that never sleeps (optional, phase 58) — 3 min
Raise an alarm on the plant broker: a fault on a station of the simulator, or
`phases/58-hermes.sh alarm-test alarms/factory-twin/Line2.REFLOW_OVEN/OVERTEMP`. Within a minute or
two the operator, which nobody prompted, writes its report: what happened, the likely cause with its
evidence, what to check, how urgent (`ls -t ~/pilot-logs/operator/alarms`, or on the phone with ntfy).
Then ask it on the Spark: `pilot-hermes chat -q "What happened on Line 2 today?"`. Ask it to restart a
machine: it cannot, and it says who should do what. Show that its terminal is a sandbox: it can run
Python and install packages there, but it cannot see the host beyond two read-only folders.

## 8b. Talk to the plant, and let the plant talk back (Essen twin, plant link on) — 5 min
In the Unreal twin, open the operator panel, select the Line 2 reflow oven and ask: "What is this oven
doing, and is it in its band?" The operator reads the live values with their nominal bands and answers
on the panel. Raise a fault on a station (the presenter's console, or a spike in the twin): the operator
investigates without a prompt, opens a CMMS work order, decides whether a reset is safe, resets the
station if it is, checks that it runs again, and reports on the panel (`kind: report`); the command is
on the panel too (`kind: action`) and in `~/pilot-logs/operator/plant-actions.jsonl`. Ask it to "send
new material to every line": it refuses (not in the allow list) and says who can. Without the twin:
`phases/58-hermes.sh sim-test "Which stations are not running?"`.

## 9. "It is all local" — 1 min
During any long step, unplug the network (or `nmcli networking off`). The agents keep working.
Only web search and web lookups stop.

## If something goes wrong
- A step stalls for minutes: press Esc, then "continue" — the lead resumes from its todo list.
- A subagent loops: stop it, tell the lead "take that part over yourself".
- The model server: `~/pilot-kit/phases/30-serve.sh status`, then `restart` (a few minutes).
