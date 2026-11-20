# An AI Agent Makes Many Decisions. Who Checks Them?

Nov 20, 2026 · @Ragav Sridharan

*An open-source decision runtime that checks an agent's decisions against evidence as it works, steps in within set bounds, and records what happened. This updates the October post with what we've since built and measured.*

## The agent that said "done"

Imagine asking an AI coding assistant to fix a bug: files sometimes fail to finish uploading. The agent reads the code, finds a likely cause, makes a change and runs a test. The test passes, and it replies: "Fixed. Uploads now complete successfully."

You merge the change. A week later, customers are still reporting failed uploads.

The agent didn't crash. Its tools worked, the code compiled and the test passed. But the test only checked that the server *accepted* the upload, not that the upload *finished*. The agent completed the steps it chose to take without ever showing that the original problem was solved.

"Done" is the decision that's easy to picture going wrong, because you see the result. But it's the last of many. Before it, the agent chose which file to change, decided a test proved the fix, and ran commands that touched your repository and the world outside it. Each of those was a decision made on the agent's own judgment, and each could have been wrong. An agent can carry out every step correctly and still fail the task, and it can finish the task while doing something along the way you never authorized. The more autonomy we give agents, the more both gaps matter.

## Step success isn't task success

Traditional software is usually explicit about success. A function returns a result, a test passes or a transaction commits.

Agents work differently. An agent receives a goal, chooses actions, interprets their results and decides what to do next. At some point it also decides it has done enough to stop. Along the way it makes assumptions:

- This is the right file to change.
- This API response means the operation succeeded.
- This document holds the current policy.
- This test proves the bug is fixed.
- This command is safe to run.
- The work stays within what I was asked to do.
- Nothing else needs checking.

Some of these assumptions are right and some aren't. A model can sound certain that something is complete, or that an action is harmless, without having shown either. So the goal is to make sure the decisions behind an agent's actions are backed by evidence, and to stop leaving the agent as the only judge of whether its own work is correct and its own actions are in bounds.

## The decisions worth checking

Completion is the obvious place to look, but an agent makes consequential decisions all the way through a task. The runtime checks claims at the points where a decision is being made:

- **Before an action.** Is this action safe and justified? Some actions can't be taken back. Deleting files, force-pushing a branch, sending a request that changes a remote system — these deserve a look before they happen, not after.
- **After an action.** Did the result actually show what the agent took it to show? An API that returns `200` is not proof that the work it stands for is done.
- **Before completion.** Have the task's required outcomes been verified, or is the agent stopping on its own say-so?

The runtime defines a plan-change checkpoint too, for when new facts should contradict an earlier assumption; today it runs wherever the harness exposes a hook for it, which for Claude Code means task start, before an action, after an action and before completion.

Not every checkpoint needs a model call, and not every uncertain decision should stop the agent. Part of the work is deciding which decisions matter enough to check.

### A gate on risky actions, not just on "done"

The check before an action is its own line of defense, and it's deliberately cheap. The runtime reads each proposed tool call and shell command and classifies its side effect: read-only, a local write, or something that reaches outside the workspace. It reads the command the way a shell would — following `bash -c`, `$(...)`, backticks and heredocs — so a destructive command hidden inside a wrapper is still seen. Read-only actions are never held up. Actions that can't be undone or that reach outside the project are the ones checked against the task's claims.

This is a best-effort reading of the command line, not a sandbox; a script can still do anything once it runs. The point is to catch the obvious, consequential cases — `rm -rf`, `git reset --hard`, `git push`, a `curl` that POSTs somewhere — before they land.

One class of action is protected in code rather than policy, so no configuration change can drop it: the agent cannot quietly turn the runtime down. Lowering the intervention level, accepting its own open gaps, stopping the runtime, or writing to its decision store are all held. An agent that could lower its own level could stop itself from being checked.

## Recording what happened isn't checking it

We already have good tools for understanding what agents do. Platforms such as LangSmith and Langfuse trace model calls, tool runs, intermediate results and evaluations. Engineers use them to diagnose failures, and we build on them rather than replace them.

But a trace only shows what happened. In our example, it would show that the agent changed the upload handler, ran the upload test, got a pass and declared the task complete. Each step looks reasonable. The trace can't tell you whether those steps actually proved that uploads finish.

The runtime adds an independent decision layer on top. It looks at what the agent is about to do, what it believes it has achieved, and what evidence that belief needs. It works with existing agents, and it can step in when an important claim hasn't been verified.

## Turning decisions into claims we can check

When the agent says "Uploads now complete successfully," it is making a claim. That claim holds only if several smaller ones do:

- The file reaches a completed state, rather than just being accepted.
- Interrupted uploads recover or fail safely.
- The original failure no longer happens.
- Existing upload behavior still works.

Some of these depend on further claims. Showing that an upload completes might mean checking that processing finished, the stored file exists and its final status is correct. Laid out together, they form a small claim graph:

&#91;embedded content: claim graph for the upload fix\]

Instead of asking a model one broad question, "Was the agent right?", we split the decision into small statements that can each be checked. Each claim carries its evidence for and against, the claims it depends on, how it will be checked, how confident the check is, and a final status.

The claims can't come only from what the agent says. If they did, an agent could leave an important requirement out of its answer and still pass every check. So the runtime also derives claims from the user's original request, and reconciles the two: any required claim that no agent claim covers is a gap, and the gap is what blocks completion. It verifies both what the agent says it did and what the task actually required.

## The cheapest reliable check should win

Checking every decision with another large language model would get expensive fast. If an agent makes 50 decisions and each one triggers several extra calls to a reasoning model, checking could cost more than the task itself.

So the runtime uses the cheapest method that can settle each claim, in tiers. If a test can show whether an upload completed, run the test. If a database query can confirm a record was saved, run the query. If the claim needs someone to interpret code, logs or documents, fall back to a model. And if the evidence doesn't support a conclusion either way, the checker says "I don't know" rather than guess.

&#91;embedded content: how one claim gets checked\]

### Why decision models make this affordable

Until recently, the model step was the bottleneck. A large chat model takes seconds per question, costs real money, and answers in free text that software then has to interpret. That is why most teams check once at the end, if at all.

A newer class of decision models is built for exactly this step. [Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev), [Laya](https://laya-ai.com/) and [OpenAI's Decisions API](https://developers.openai.com/api/docs/guides/decisions) answer structured questions (yes/no, a choice, a score) instead of writing text. TypeSafe reports answers in 70 to 500 milliseconds for Jev, against 3 to 329 seconds for frontier chat models. OpenAI describes its Decisions API as ten times faster than its standard chat API. These are the vendors' figures, not ours. The runtime wires a decision model in as the middle tier, between deterministic checks and a full language-model judge.

A check then looks like this:

- *Claim:* the upload reached its completed state.
- *Evidence:* the API response, the upload status and the test output.
- *Question:* does this evidence show that the upload completed?
- *Result:* supported, unsupported or uncertain.

Decision models can't write text, so a language model still has to break the task into claims. The decision model then judges each one.

Two cautions apply. A probability from a model is not automatically a trustworthy measure of correctness, so we still need to measure accuracy, calibrate where we can and decide when to abstain. And a decision model can't replace an executable test. The goal isn't to swap testing for AI. It is to use deterministic checks where they work and model judgments where they are needed, so that the cost of checking a decision stays in line with what the check is worth.

## Asking how a claim could be wrong

A claim can look well supported and still be wrong. The agent and its checker might miss the same assumption, trust the same misleading evidence or read an ambiguous result the same way.

For consequential decisions, the runtime adds an independent critic. At task start it reviews the claims; once per run it challenges the supported high-risk ones. Instead of confirming the agent's conclusion, the critic tries to break it. Say an authorized security-testing agent reports an access-control vulnerability. The critic might ask whether the agent compared the right test accounts, whether a session or test-setup error could explain the response, whether the finding reproduces, and whether there is enough evidence to mark it confirmed.

This borrows from [When Your AI Needs an Enemy](https://jatinmishra27.medium.com/when-your-ai-needs-an-enemy-the-case-for-adversarial-agents-30a906b2273b), Jatin Mishra's case for adversarial agents. We don't want long debates between agents, though. The critic has to name a specific weakness, point to the missing or contradictory evidence and suggest a check. If the objection holds, the agent reconsiders. If not, the work continues. The number of objections is capped, and we measure both sides: how often a critic prevents a real failure, and how often it disrupts a correct decision. More disagreement is only useful if it leads to better outcomes.

## The agent gets a chance to correct itself

Spotting a bad decision is useful, but the aim is for the agent to finish the original task successfully.

Suppose our upload agent tries to finish without checking that the upload reached its final state. The checker notices the missing evidence. Instead of just logging a warning, the runtime sends back feedback the agent can act on, in three parts — the claim, the gap, and what to do:

*"The test shows the upload request was accepted, not that processing completed. Check the final upload status before marking this task finished."*

The agent runs a suitable test, reads the result and carries on. How far the runtime can go is a setting, not an all-or-nothing switch. It runs at one of four levels — observe, advise, gate, or ask a human — and only gate and ask-human actually hold the agent. Raising the level takes effect on the next event; lowering it takes effect only on the next session, so an agent can't relax its own checks mid-task. Interventions are bounded: a claim can be blocked only so many times before the runtime backs off, so a bad check can't trap a good run. And the whole thing fails open. If the runtime is down or slow, the action is allowed and recorded as unchecked, rather than blocking the agent.

Harnesses differ in how much control they give. Some let a plugin pause the agent and wait for a verdict; others only allow observation or advice. The runtime reads what each harness supports and offers the levels it can actually enforce, rather than claiming access to every decision.

## When the agent keeps making the same mistake

Checking during a task catches errors. But if the same error shows up in hundreds of runs, we shouldn't have to correct it hundreds of times.

[Harness²](https://github.com/google-research/harness2), from Google Research, improves an agent's setup (its prompts, tools, skills and plugins) by proposing changes, trying them on the task and keeping what works. We've applied the same idea to the decision runtime: the miner, the proposer and the trial that make up this loop are built. What's missing is the proof — it hasn't yet run end to end on a live cycle, so we don't yet know whether the changes it proposes make agents more successful.

Say we keep seeing coding agents declare tasks complete after running tests that don't cover the original failure. The system could spot the pattern and propose a rule: for this kind of task, the original failure must be shown fixed before the agent can finish. We would then test that rule against the current setup, measuring how many more tasks succeed, whether it adds needless checks or leaves agents stuck, and what it costs in time and money. We adopt it only if it does better on tasks held out from tuning.

Critics can feed this loop too. A valid objection shouldn't vanish once the agent fixes the immediate problem. It should become a regression case that future versions of the runtime are tested against.

&#91;embedded content: two loops · during a run and between runs\]

The result is two loops. During a task, the runtime checks, challenges and corrects. Across tasks, it learns from failures, proposes changes, tests them and keeps or rejects them. The first helps the current agent; the second makes later runs more reliable. The first loop runs today; the second is what we're building next.

## It should work with the agent you already use

Developers shouldn't have to adopt another agent framework to get better checks. The runtime connects to existing agents through the hooks, plugins and SDKs they already offer. The first integration ships for **Claude Code**, as a plugin whose hooks call the runtime at task start, before and after each tool use, and before the agent stops. Codex and DeepSeek Harness are next.

There are practical reasons for building it this way:

- **The checker stays separate from the agent.** A model reviewing its own work tends to share its own blind spots. A separate runtime, with its own choice of models per role, gives a second view.
- **Hooks fire at the right moments.** These harnesses can run code before a tool is used and before the agent stops, which are the points where claims need checking.
- **One set of checks covers several agents.** Teams that use more than one agent get the same rules and one decision record, whichever agent did the work.
- **Fair comparisons are easy.** The same agent can run the same task with the runtime switched on and off.

The first version runs locally, lets teams choose their own models for checking, and records every verdict where the observability tools they already use can reach it.

## Trust is more than an audit log

As agents start working across business systems, writing code, processing documents and making recommendations, organizations need to know more than whether an agent finished. They need to know whether it acted within its authority, whether its conclusions were justified, and whether someone can reconstruct and challenge its decisions later.

Take an agent assessing a vendor's security. It reports: *"The vendor enforces multi-factor authentication."* The useful follow-ups are what evidence supports that, whether the evidence is current, whether it covers all relevant users, and whether it shows a real technical control or just a line in a questionnaire. Every verdict the runtime reaches lands in a local decision record, linked to the evidence it rested on, the checks that ran, any open uncertainty and the final outcome.

This lines up with emerging approaches to agent governance in Singapore. IMDA's [Model AI Governance Framework for Agentic AI](https://www.imda.gov.sg/-/media/imda/files/about/emerging-tech-and-research/artificial-intelligence/mgf-for-agentic-ai.pdf) sets the broad approach. Its companion [Starter Kit for Testing Agentic Systems for Safety and Reliability](https://www.imda.gov.sg/assets/603572eb-724a-46cf-ac12-14fe38e1558c.pdf) asks testers to look beyond the final output: whether the agent actually performed its actions, stayed within its boundaries and respected human approvals. One of the metrics it suggests is claim-action consistency, which is close to what this runtime checks. A decision record can support:

- **Accountability:** which decisions were made, and on what evidence.
- **Risk management:** which decisions needed extra checks or a person's approval.
- **Traceability:** what was proposed, what actually ran, and what happened next.
- **Continuous assurance:** whether checks and interventions are improving outcomes over time.

A record alone doesn't make an agent safe, though. A model's approval is no substitute for access controls, explicit authorization, human responsibility or organizational governance. For the security-testing work, the environment boundary is enforced in the sandbox's own network configuration; the runtime's scope claims are a second line, not the control. We see the decision layer as one part of making agent behavior verifiable, alongside those controls.

## Does it actually make agents more successful?

Building a system that flags questionable decisions is easy. Showing that it helps agents complete more tasks is harder, and it's the question that matters most. Here is where we are.

**The runtime works end to end.** In the first live runs inside Claude Code, the deterministic completion gate ran on every event across 32 runs with nothing slipping through unchecked. Over two rounds of fixes, its false interventions — blocks that asked for evidence already present — dropped from 19 to 1. When an agent tried to stop before showing the original failure was fixed, the gate held it, the agent produced the evidence, and the next stop was allowed.

**But our own benchmark hasn't rendered a verdict yet.** The four tasks we ran were too easy: the agent solved all of them with the runtime switched off, so no block ever changed an outcome. The gate cost about 17% more and 14 seconds per run, all of it spent asking for a failing test the agent could in fact produce. That tells us the mechanism is sound; it doesn't yet tell us the gate wins. For that we need harder tasks where an unaided agent can fail, which is the next benchmark.

**The ideas have already earned their keep elsewhere.** In our vulnerability-reconciliation platform, an assistant called Ask Tracy answers analysts' questions about their findings. Its only safeguard was that every issue id it cited had come back from a tool. We ported the runtime's approach into it: break the question into needs, settle each need with code where code can and a fast decision model (Jev) where it can't, and never block on an uncertain result. The needs step split 28 of 32 test questions exactly and found all 68 expected needs. Live on our own environment, phase one got 8 of 8 answers right and sent back an answer that had invented issue ids; with Jev added, 9 of 9 were right with no false rejections, and Jev scored the judgment calls between 0.86 and 0.96 in about 300 milliseconds. These catch the failures the old check couldn't see: wrong numbers, dropped parts of a question, detail the analyst asked for and didn't get.

Our main benchmark remains **coding agents** on real, reproducible tasks, with hidden tests the agent never sees deciding whether each task was really done. Alongside it we'll run a smaller pilot with **authorized security-testing agents** in isolated, deliberately vulnerable applications, where the agent must produce findings that can be independently verified without leaving the approved environment. We plan to compare:

| Approach | What we want to learn |
| --- | --- |
| Unmodified agent | How often does the agent succeed on its own? |
| Agent that always reruns the tests | Does a simple rule close most of the gap? |
| Agent with verification instructions | Is a checklist or prompt enough? |
| Agent tuned with Harness² alone | How much comes from tuning the setup, without per-decision checks? |
| Agent with our decision runtime | Do claims and active checks improve completion? |
| Runtime plus the adversarial critic | Does independent criticism add anything? |
| Runtime plus learned policies | Do improvements found on earlier tasks carry over to new ones? |

The main measure is end-to-end task success, judged independently of our own checker. We'll also report total cost, cost per successful task, latency, false interventions, and cases where the runtime made a successful run worse. If simple instructions or Harness² alone work as well as our approach, we'll report that. If the critic costs more than it saves, it shouldn't be on by default. The results, not the architecture, should decide which parts stay.

## Building it in the open

We're developing this as an open-source project, the **Agent Decision Runtime**. The first milestone — a working integration with one agent harness, a reproducible benchmark, and an honest account of what the checks cost — is largely in place: the Claude Code integration runs, the deterministic gate is proven as plumbing, and the risk gate, the tiered verifier and the critic are built. What's left is the benchmark on hard tasks that can actually separate a win from noise, and after it the learning loop that turns repeated failures into tested policy changes.

The longer-term aim is to help agents make better decisions, show that their important claims are true and learn from their mistakes, without developers having to rebuild their agents.

We'd like to hear from people who have seen an agent confidently complete the wrong task, stop too early, run a command they wish it hadn't, or miss important evidence. If you build agents with Codex, Claude Code, DeepSeek Harness or another framework, tell us which decisions you'd most want checked, what kinds of intervention you'd allow, and what evidence would convince you that a system like this makes your agents better.

An agent saying "done" should start a check, not end the conversation — and so should an agent about to do something it can't take back.

## Related work and references

- [Harness²: Recursive Agent Harnessing for an Open World](https://github.com/google-research/harness2), Google Research
- [When Your AI Needs an Enemy: The Case for Adversarial Agents](https://jatinmishra27.medium.com/when-your-ai-needs-an-enemy-the-case-for-adversarial-agents-30a906b2273b), Jatin Mishra
- [Introducing System One Models and Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev), TypeSafe AI
- [Decisions API](https://developers.openai.com/api/docs/guides/decisions), OpenAI
- [Laya decision models](https://laya-ai.com/)
- [LangSmith](https://www.langchain.com/langsmith) and [Langfuse](https://langfuse.com/), evaluation and observability platforms
- [Starter Kit for Testing Agentic Systems for Safety and Reliability](https://www.imda.gov.sg/assets/603572eb-724a-46cf-ac12-14fe38e1558c.pdf), version 1.0, October 2026, published on IMDA's site
- [Model AI Governance Framework for Agentic AI](https://www.imda.gov.sg/-/media/imda/files/about/emerging-tech-and-research/artificial-intelligence/mgf-for-agentic-ai.pdf), IMDA, Singapore, version 1.5, updated June 2026
