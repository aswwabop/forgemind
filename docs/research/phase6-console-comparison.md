# Phase 6 console comparison

**Research and design review · 15 December 2026**

## Decision under review

Can one trusted operator start with a graph ID after a restart, identify which
node stopped progress, and explain the evidence without seeing private text
or changing a task? This is the first release test in the
[Phase 6 proposal](next-steps.md). The [roadmap](../roadmap.md) puts the
console before the SDK and observer, and reserves writes for separate work.

The [read model](../../src/forgemind/readmodel.py) already supplies frozen
task, event-page and graph projections. An event page observes one task
version. Two pages may observe different versions. A graph includes the tasks
and their parent names together. These are the building blocks for a local
diagnostic view. The HTTP listener and user interface are still proposals.

## Comparison scope

Compare LangSmith, LangGraph Studio, AutoGen Studio, CrewAI, Temporal UI and
Airflow UI on what the operator can establish, what crosses the trust boundary,
and how the view recovers when live updates stop. Separate documented product
behavior from recommendations for ForgeMind.

## Working decision

Use the dependency table to find the first unsuccessful parent. Use that
parent's journal to distinguish a recorded failure from an inference about a
child. Keep the graph and its table on one read. Opening the task detail and
paging its history are new reads, each of which can be newer than the graph.
Show the version beside each view until the views agree.

| Operator question | Evidence available today | Limit on the answer |
| --- | --- | --- |
| Which branch needs attention? | Graph node, parent names and embedded task status | Dependencies do not record a unique cause of cancellation. |
| What failed? | A task failure event and its projected reason code | A reason outside the fixed mapping becomes `unknown`. |
| Is history complete? | The page version and nullable continuation | The end refers to this read. Later commits may add events. |
| Is it safe to show? | Frozen fields selected by the read service | Names are visible and still need safe rendering. Transport and log controls remain open. |
