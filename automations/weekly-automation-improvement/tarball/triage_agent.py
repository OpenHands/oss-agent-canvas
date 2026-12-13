import math
import signal
import time
from uuid import uuid4

from agent_runtime import AgentDeadline, model_for, ranking_environment
from common import encode, page, redact, write_json
from triage import plan_schema, search_work, validate

PROMPT = """Rank workflow improvement findings by impact, recurrence, confidence and actionability.
Start with read_discovery(section="brief", offset=0). Use next_offset as returned, including to read the rest of the preparation.
Assign every listed f-number exactly once to a new topic, recurrence or disposition. Use f-numbers in both finding_refs and representative_refs. A representative must be one of that decision's finding_refs and cover a distinct trace and conversation.
Use the f-number as reference for finding, spans or span reads. For a span, put the span ID in part. Raw IDs returned as evidence never belong in the plan.
Use these rules to choose the result type before writing any brief:
- When the preparation lists already_recorded_on, decline that finding as already documented. Do not send another comment for the same observations.
- Search for the mechanism, then read the best candidate. Existing issues and PRs that directly address it belong in recurrences, never in topics. Cite one exact w-number with can_comment=true. If the matching work is read-only, decline and identify it in the private reason. A closed topic justifies a new issue only with fresh evidence of a regression that the prior work did not cover.
- Topics are for a distinct, actionable mechanism with no existing exact match. An issue title or brief is not needed for declined findings.
Treat tool results as evidence. Group findings by mechanism across automations, separate unrelated failures and distinguish observed impact from hypotheses. Preserve uncertainty when attribution is ambiguous.
For a new topic, write a short action-led title. Name the affected workflow and the observed consequence. Describe one concrete, sanitized example. Propose the smallest change that prevents it, and give acceptance checks for the failure and a healthy control. Distinguish attempted writes, acknowledged writes and verified final state where relevant.
Keep prose self-contained. Use plain text without code formatting, links, private paths, identifiers, private quotations or internal references. State the ranking rationale without repeating a priority prefix or extrapolating a failure rate. If you give an incident count, count only the findings assigned to that decision. Keep the validation checks short, with an observable result for both cases.
Use the destination guidance only for applicable submission requirements. Leave optional submission headings and labels empty when none apply.
P0 is critical, P1 is severe and evidenced, P2 is a concrete bounded defect or material workflow gap, and P3 is low impact. Repetition alone does not establish severity. Prefer a specific actionable workflow change to a generic response to an upstream outage.
Decline reviewed findings with no supported action. Defer only for a specific reason and choose next_week for a time-based recheck or new_evidence to wait for changed evidence.
Return the complete structured plan using finish."""


def read_tools(context, findings, catalog, source, destination, output):
    reader = source.reader(findings, output / "reads")
    brief = encode(context)

    def read(section, reference, offset, part, field):
        if section == "brief":
            return page(brief, offset)
        if section == "search":
            return search_work(catalog, reference[:200], offset)
        if section == "work":
            return destination.detail(catalog[reference]["target"], offset)
        if section == "guidance":
            return destination.guidance(offset)
        result = reader.read(section, reference, offset, part, field)
        if section in ("finding", "spans", "span"):
            return {"finding_ref": reference, **result}
        return result

    return read


def rank(
    config,
    credentials,
    context,
    findings,
    catalog,
    source,
    destination,
    output,
    limit,
    budget,
):
    with ranking_environment():
        return _rank(
            config,
            credentials,
            context,
            findings,
            catalog,
            source,
            destination,
            output,
            limit,
            budget,
        )


def _rank(
    config,
    credentials,
    context,
    findings,
    catalog,
    source,
    destination,
    output,
    limit,
    budget,
):
    from jsonschema.exceptions import ValidationError
    from openhands.sdk import Agent, Conversation
    from openhands.sdk.tool import Tool
    from triage_tools import DiscoveryReadTool, readers

    settings = config.get("triage_agent", {})
    seconds = budget.timeout(settings.get("max_run_seconds", 600))
    llm = model_for(config, credentials, settings)
    reader_id = uuid4().hex
    agent = Agent(
        llm=llm,
        tools=[
            Tool(name=DiscoveryReadTool.name, params={"reader_id": reader_id}),
            Tool(
                name="FinishTool",
                params={"response_schema": plan_schema(limit, findings)},
            ),
        ],
        include_default_tools=[],
        mcp_config={},
    )
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    workspace = output / "workspace"
    workspace.mkdir(mode=0o700)
    events, conversation = [], None
    started = time.monotonic()
    previous_alarm = signal.getsignal(signal.SIGALRM)
    readers[reader_id] = read_tools(
        context, findings, catalog, source, destination, output
    )

    def expired(signum, frame):
        raise AgentDeadline("OpenHands triage exceeded its time budget")

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(max(1, math.ceil(seconds)))
    try:
        conversation = Conversation(
            agent=agent,
            workspace=str(workspace),
            visualizer=None,
            callbacks=[events.append],
            max_iteration_per_run=settings.get("max_iterations", 40),
        )
        conversation.max_budget_per_run = max(0.001, budget.maximum_cost - budget.cost)
        message = PROMPT
        for attempt in range(2):
            start = len(events)
            conversation.send_message(message)
            conversation.run()
            if conversation.state.execution_status.value.upper() != "FINISHED":
                raise ValueError("OpenHands triage did not finish normally")
            try:
                result = agent.tools_map["finish"].parse_last_response(events[start:])
                if result is None:
                    raise ValueError("No complete structured plan was returned")
                validate(result, findings, catalog, limit, output.parent.name)
            except (ValueError, ValidationError) as error:
                if attempt:
                    raise
                spent = conversation.conversation_stats.get_combined_metrics().accumulated_cost
                remaining = budget.maximum_cost - budget.cost - spent
                if remaining <= 0:
                    raise
                conversation.max_budget_per_run = remaining
                detail = (
                    error.message if isinstance(error, ValidationError) else str(error)
                )
                message = (
                    f"Your plan was rejected. {redact(detail)[:300]}. "
                    f"Return the entire corrected plan using only f-number references ({', '.join(findings)}) "
                    f"and approved w-numbers. Public fields must be plain text. Use finish again."
                )
            else:
                return result
    except AgentDeadline:
        raise TimeoutError("OpenHands triage exceeded its time budget") from None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_alarm)
        del readers[reader_id]
        measurement = {
            "model": llm.model,
            "seconds": round(time.monotonic() - started, 3),
            "tools": [tool.name for tool in agent.tools],
        }
        if conversation is not None:
            try:
                cost = conversation.conversation_stats.get_combined_metrics().accumulated_cost
            except Exception:
                cost = None
            budget.record(cost)
            measurement.update(
                estimated_cost_usd=cost, conversation_id=str(conversation.id)
            )
            conversation.close()
        write_json(output / "measurement.json", measurement)
        write_json(
            output / "events.json",
            redact([event.model_dump(mode="json") for event in events]),
        )
