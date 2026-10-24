# Your AI Agent Said “Done.” Who Checked?

Oct 24, 2026 · @Ragav Sridharan

*An open-source decision runtime to help AI agents make better decisions, check their work and learn from their mistakes.*

## The agent that said “done”

Imagine asking an AI coding assistant to fix a bug: files sometimes fail to finish uploading. The agent reads the code, finds a likely cause, makes a change and runs a test. The test passes, and it replies: “Fixed. Uploads now complete successfully.”

You merge the change. A week later, customers are still reporting failed uploads.

The agent didn’t crash. Its tools worked, the code compiled and the test passed. But the test only checked that the server *accepted* the upload, not that the upload *finished*. The agent completed the steps it chose to take without ever showing that the original problem was solved.

An agent can carry out every step correctly and still fail the task. The more autonomy we give agents, the more that gap matters.

## Step success isn’t task success

Traditional software is usually explicit about success. A function returns a result, a test passes or a transaction commits.

Agents work differently. An agent receives a goal, chooses actions, interprets their results and decides what to do next. At some point it also decides it has done enough to stop. Along the way it makes assumptions:

- This is the right file to change.
- This API response means the operation succeeded.
- This document holds the current policy.
- This test proves the bug is fixed.
- Nothing else needs checking.

Some of these assumptions are right and some aren’t. A model can sound certain that something is complete without having shown it. So the goal is to make sure the decisions behind an agent’s actions are backed by evidence, and to stop leaving the agent as the only judge of whether its work is correct.

## Recording what happened isn’t checking it

We already have good tools for understanding what agents do. Platforms such as LangSmith and Langfuse trace model calls, tool runs, intermediate results and evaluations. Engineers use them to diagnose failures, and we plan to build on them.

But a trace only shows what happened. In our example, it would show that the agent changed the upload handler, ran the upload test, got a pass and declared the task complete. Each step looks reasonable. The trace can’t tell you whether those steps actually proved that uploads finish.

We want to add an independent decision layer. It would look at what the agent is about to do, what it believes it has achieved, and what evidence that belief needs. It should work with existing agents, and it should be able to step in when an important claim hasn’t been verified.

## Turning decisions into claims we can check

When the agent says “Uploads now complete successfully,” it is making a claim. That claim holds only if several smaller ones do:

- The file reaches a completed state, rather than just being accepted.
- Interrupted uploads recover or fail safely.
- The original failure no longer happens.
- Existing upload behavior still works.

Some of these depend on further claims. Showing that an upload completes might mean checking that processing finished, the stored file exists and its final status is correct. Laid out together, they form a small claim graph:

&#91;embedded content: claim graph for the upload fix\]

Instead of asking a model one broad question, “Was the agent right?”, we split the decision into small statements that can each be checked. Each claim carries its evidence for and against, the claims it depends on, how it will be checked, how confident the check is, and a final status.

The claims can’t come only from what the agent says. If they did, an agent could leave an important requirement out of its answer and still pass every check. So we also derive claims from the user’s original request, and verify both what the agent says it did and what the task actually required.

## Checking throughout the run, not only at “done”

Completion is the obvious place to start, but agents make important decisions all the way through a task. Before changing a file, an agent is assuming it found the right place to change. After calling an API, it may take the response as proof of success. When it picks a next step, it assumes the evidence so far is enough.

The runtime could check claims at four points:

- **Before an action:** is the proposed action justified by the evidence so far?
- **After an action:** did the result show what the agent expected it to show?
- **When the plan changes:** do new facts contradict earlier assumptions?
- **Before completion:** have the task’s required outcomes been verified?

Not every checkpoint needs a model call, and not every uncertain decision should stop the agent. Part of the work is deciding which decisions matter enough to check.

## The cheapest reliable check should win

Checking every decision with another large language model would get expensive fast. If an agent makes 50 decisions and each one triggers several extra calls to a reasoning model, checking could cost more than the task itself.

So we use the cheapest method that can settle each claim. If a test can show whether an upload completed, run the test. If a database query can confirm a record was saved, run the query. If the claim needs someone to interpret code, logs or documents, use a model to weigh the evidence. And if the evidence doesn’t support a conclusion either way, the checker should be able to say “I don’t know.”

&#91;embedded content: how one claim gets checked\]

### Why decision models make this affordable

Until recently, the model step was the bottleneck. A large chat model takes seconds per question, costs real money, and answers in free text that software then has to interpret. That is why most teams check once at the end, if at all.

A newer class of decision models is built for exactly this step. [Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev), [Laya](https://laya-ai.com/) and [OpenAI’s Decisions API](https://developers.openai.com/api/docs/guides/decisions) answer structured questions (yes/no, a choice, a score) instead of writing text. TypeSafe reports answers in 70 to 500 milliseconds for Jev, against 3 to 329 seconds for frontier chat models. OpenAI describes its Decisions API as ten times faster than its standard chat API. These are the vendors’ figures, not ours. If they hold up, checking every important decision becomes affordable.

A check then looks like this:

- *Claim:* the upload reached its completed state.
- *Evidence:* the API response, the upload status and the test output.
- *Question:* does this evidence show that the upload completed?
- *Result:* supported, unsupported or uncertain.

Decision models can’t write text, so a language model still has to break the task into claims. The decision model then judges each one.

Two cautions apply. A probability from a model is not automatically a trustworthy measure of correctness, so we still need to measure accuracy, calibrate where we can and decide when to abstain. And a decision model can’t replace an executable test. The goal isn’t to swap testing for AI. It is to use deterministic checks where they work and model judgments where they are needed, so that the cost of checking a decision stays in line with what the check is worth.

## Asking how a claim could be wrong

A claim can look well supported and still be wrong. The agent and its checker might miss the same assumption, trust the same misleading evidence or read an ambiguous result the same way.

For consequential decisions, we add an independent critic. Instead of confirming the agent’s conclusion, the critic tries to break it. Say an authorized security-testing agent reports an access-control vulnerability. A critic might ask whether the agent compared the right test accounts, whether a session or test-setup error could explain the response, whether the finding reproduces, and whether there is enough evidence to mark it confirmed.

This borrows from [When Your AI Needs an Enemy](https://jatinmishra27.medium.com/when-your-ai-needs-an-enemy-the-case-for-adversarial-agents-30a906b2273b), Jatin Mishra’s case for adversarial agents. We don’t want long debates between agents, though. The critic has to name a specific weakness, point to the missing or contradictory evidence and suggest a check. If the objection holds, the agent reconsiders. If not, the work continues.

We will measure both sides: how often a critic prevents a real failure, and how often it disrupts a correct decision. More disagreement is only useful if it leads to better outcomes.

## The agent gets a chance to correct itself

Spotting a bad decision is useful, but the aim is for the agent to finish the original task successfully.

Suppose our upload agent tries to finish without checking that the upload reached its final state. The checker notices the missing evidence. Instead of just logging a warning, the runtime sends back feedback the agent can act on:

*“The test shows the upload request was accepted, not that processing completed. Check the final upload status before marking this task finished.”*

The agent runs a suitable test, reads the result and carries on. This is where evaluation becomes active intervention. The runtime doesn’t replace the agent’s own planning. It needs a point in the harness where it can inspect an important decision and, where the harness allows, ask for a rethink or a check.

Harnesses differ in how much control they give. Some let a plugin pause the agent and wait for a verdict; others only allow observation or advice. We will document what each one supports rather than claim access to every decision.

## When the agent keeps making the same mistake

Checking during a task catches errors. But if the same error shows up in hundreds of runs, we shouldn’t have to correct it hundreds of times.

[Harness²](https://github.com/google-research/harness2), from Google Research, improves an agent’s setup (its prompts, tools, skills and plugins) by proposing changes, trying them on the task and keeping what works. We want to apply the same idea to the decision runtime.

Say we keep seeing coding agents declare tasks complete after running tests that don’t cover the original failure. The system could spot the pattern and propose a rule: for this kind of task, the original failure must be shown fixed before the agent can finish. We would then test that rule against the current setup, measuring how many more tasks succeed, whether it adds needless checks or leaves agents stuck, and what it costs in time and money. We adopt it only if it does better on tasks held out from tuning.

Critics can feed this loop too. A valid objection shouldn’t vanish once the agent fixes the immediate problem. It should become a regression case that future versions of the runtime are tested against.

&#91;embedded content: two loops · during a run and between runs\]

The result is two loops. During a task, the runtime checks, challenges and corrects. Across tasks, it learns from failures, proposes changes, tests them and keeps or rejects them. The first helps the current agent; the second makes later runs more reliable.

## It should work with the agent you already use

Developers shouldn’t have to adopt another agent framework to get better checks. We’re building an open-source runtime that connects to existing agents through the hooks, plugins and SDKs they already offer. We are starting with **Codex, Claude Code and DeepSeek Harness**, plus custom agents that expose the right events.

There are practical reasons for building it this way:

- **The checker stays separate from the agent.** A model reviewing its own work tends to share its own blind spots. A separate runtime, with its own choice of models, gives a second view.
- **Hooks fire at the right moments.** These harnesses can run code before a tool is used and before the agent stops, which are the points where claims need checking.
- **One set of checks covers several agents.** Teams that use more than one agent get the same rules and one decision record, whichever agent did the work.
- **Fair comparisons are easy.** The same agent can run the same task with the runtime switched on and off.

The first version will run locally, let teams choose their own models for checking, and export results to the observability tools they already use. We’ll publish the detailed architecture separately. Not every integration exists yet, and we’ll say which ones do.

## Trust is more than an audit log

As agents start working across business systems, writing code, processing documents and making recommendations, organizations need to know more than whether an agent finished. They need to know whether it acted within its authority, whether its conclusions were justified, and whether someone can reconstruct and challenge its decisions later.

Take an agent assessing a vendor’s security. It reports: *“The vendor enforces multi-factor authentication.”* The useful follow-ups are what evidence supports that, whether the evidence is current, whether it covers all relevant users, and whether it shows a real technical control or just a line in a questionnaire. A good decision record links the conclusion to its evidence, the checks that ran, any open uncertainty and the final outcome.

This lines up with emerging approaches to agent governance in Singapore. IMDA’s [Model AI Governance Framework for Agentic AI](https://www.imda.gov.sg/-/media/imda/files/about/emerging-tech-and-research/artificial-intelligence/mgf-for-agentic-ai.pdf) sets the broad approach. Its companion [Starter Kit for Testing Agentic Systems for Safety and Reliability](https://www.imda.gov.sg/assets/603572eb-724a-46cf-ac12-14fe38e1558c.pdf) asks testers to look beyond the final output: whether the agent actually performed its actions, stayed within its boundaries and respected human approvals. One of the metrics it suggests is claim-action consistency, which is close to what this runtime checks. A decision record can support:

- **Accountability:** which decisions were made, and on what evidence.
- **Risk management:** which decisions needed extra checks or a person’s approval.
- **Traceability:** what was proposed, what actually ran, and what happened next.
- **Continuous assurance:** whether checks and interventions are improving outcomes over time.

A record alone doesn’t make an agent safe, though. A model’s approval is no substitute for access controls, explicit authorization, human responsibility or organizational governance. We see the decision layer as one part of making agent behavior verifiable, alongside those controls.

## Can we actually make agents more successful?

Building a system that flags questionable decisions is easy. Showing that it helps agents complete more tasks is harder, and it’s the question that matters most.

Our main benchmark is **coding agents** on real, reproducible tasks: fixing an asynchronous upload bug, implementing an API change or repairing a failing integration. Hidden tests the agent never sees decide whether each task was really done. Alongside it, we’ll run a smaller pilot with **authorized security-testing agents** in isolated, deliberately vulnerable applications, where the agent must produce findings that can be independently verified without leaving the approved environment.

We plan to compare:

| Approach | What we want to learn |
| --- | --- |
| Unmodified agent | How often does the agent succeed on its own? |
| Agent that always reruns the tests | Does a simple rule close most of the gap? |
| Agent with verification instructions | Is a checklist or prompt enough? |
| Agent tuned with Harness² alone | How much comes from tuning the setup, without per-decision checks? |
| Agent with our decision runtime | Do claims and active checks improve completion? |
| Runtime plus the adversarial critic | Does independent criticism add anything? |
| Runtime plus learned policies | Do improvements found on earlier tasks carry over to new ones? |

The main measure is end-to-end task success, judged independently of our own checker. We’ll also report total cost, cost per successful task, latency, false interventions, and cases where the runtime made a successful run worse.

If simple instructions or Harness² alone work as well as our approach, we’ll report that. If the critic costs more than it saves, it shouldn’t be on by default. And if the runtime doesn’t improve real task success, we won’t have shown its central value. The results, not the architecture, should decide which parts stay.

## Building it in the open

We’re developing this as an open-source project called **Agent Decision Runtime**. The first milestone is a working integration with one existing agent harness, a reproducible benchmark, and a clear account of what improved, what didn’t and what the extra checks cost.

The longer-term aim is to help agents make better decisions, show that their important claims are true and learn from their mistakes, without developers having to rebuild their agents.

We’d like to hear from people who have seen an agent confidently complete the wrong task, stop too early or miss important evidence. If you build agents with Codex, Claude Code, DeepSeek Harness or another framework, tell us which decisions you’d most want checked, what kinds of intervention you’d allow, and what evidence would convince you that a system like this makes your agents better.

An agent saying “done” should start a check, not end the conversation.

## Related work and references

- [Harness²: Recursive Agent Harnessing for an Open World](https://github.com/google-research/harness2), Google Research
- [When Your AI Needs an Enemy: The Case for Adversarial Agents](https://jatinmishra27.medium.com/when-your-ai-needs-an-enemy-the-case-for-adversarial-agents-30a906b2273b), Jatin Mishra
- [Introducing System One Models and Jev](https://typesafe.ai/blog/introducing-system-one-models-and-jev), TypeSafe AI
- [Decisions API](https://developers.openai.com/api/docs/guides/decisions), OpenAI
- [Laya decision models](https://laya-ai.com/)
- [LangSmith](https://www.langchain.com/langsmith) and [Langfuse](https://langfuse.com/), evaluation and observability platforms
- [Starter Kit for Testing Agentic Systems for Safety and Reliability](https://www.imda.gov.sg/assets/603572eb-724a-46cf-ac12-14fe38e1558c.pdf), version 1.0, October 2026, published on IMDA’s site
- [Model AI Governance Framework for Agentic AI](https://www.imda.gov.sg/-/media/imda/files/about/emerging-tech-and-research/artificial-intelligence/mgf-for-agentic-ai.pdf), IMDA, Singapore, version 1.5, updated June 2026
