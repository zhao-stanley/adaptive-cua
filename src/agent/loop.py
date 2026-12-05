"""Sequential, resumable browser-agent loop with bounded model requests."""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass

from src.agent.config import AgentConfig
from src.agent.model import ModelError, OpenAIModel
from src.agent.pricing import usage_cost
from src.agent.tools import parse_arguments
from src.browser.session import BrowserSession
from src.ops.trace import RunTrace
from src.representation.baselines import create_observations
from src.representation.visual import ObservationError, inspection_region


@dataclass(frozen=True)
class AgentOutcome:
    status: str
    message: str


def interrupted_output(call_id: str, error: str) -> dict:
    """
    Build the tool result that closes a call whose execution was cut short.

    Params:
        call_id: ID of the model's function call.
        error: Message telling the model what to do next.

    Returns:
        A function_call_output history item marking the outcome as unknown.
    """
    output = {"status": "interrupted", "executed": None, "error": error}
    return {"type": "function_call_output", "call_id": call_id, "output": json.dumps(output)}


def response_text(outputs: list[dict]) -> str:
    """
    Join the user-facing text of a model response.

    Params:
        outputs: The response's output items.

    Returns:
        Every output_text part of every message item, separated by newlines.
    """
    parts = []
    for item in outputs:
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") == "output_text":
                parts.append(part["text"])
    return "\n".join(parts)


class Agent:
    def __init__(self, session: BrowserSession, model, config: AgentConfig):
        self.session = session
        self.model = model
        self.config = config
        self.history: list[dict] = []
        self.total_tokens = 0
        self.total_cost = 0.0
        self.context_tokens = 0
        self.compaction_floor = 0
        self.compaction_rebase_pending = False
        self.deadline = None
        self.compaction_disabled = False
        self.observations = create_observations(
            config.observation_mode,
            full_refresh_interval=config.full_refresh_interval,
        )
        self.trace = RunTrace(config.trace_dir)
        self.trace.event("start", model=config.model, observation_mode=config.observation_mode)

    def close(self):
        try:
            self.model.close()
        finally:
            self.trace.close()

    def _unanswered_calls(self) -> list[dict]:
        """
        Find function calls in history that have no matching output yet.

        Returns:
            The unanswered function_call items, in history order.
        """
        answered = {item["call_id"] for item in self.history if item.get("type") == "function_call_output"}
        calls = [item for item in self.history if item.get("type") == "function_call"]
        return [call for call in calls if call["call_id"] not in answered]

    def _over_cost(self) -> bool:
        """
        Check whether the task has reached its spending cap.

        Returns:
            True if the dollar cost so far is at or above max_cost_usd.
        """
        return self.total_cost >= self.config.max_cost_usd

    def _budget_outcome(self, deadline: float, where: str) -> AgentOutcome | None:
        """
        Stop the task if it is past its deadline or spending cap.

        Params:
            deadline: time.monotonic() value at which the task must stop.
            where: Short phrase saying when the limit was hit, for the message.

        Returns:
            An "over_budget" outcome for the spending cap, a "limit" outcome for the deadline, or None.
        """
        if self._over_cost():
            return AgentOutcome("over_budget", f"Spending cap reached {where}. Browser remains open.")
        if time.monotonic() >= deadline:
            return AgentOutcome("limit", f"Time limit reached {where}. Browser remains open.")
        return None

    def _repair_pending_calls(self):
        """Keep history valid if interruption happens between response and tool output."""
        for call in self._unanswered_calls():
            error = "Observe before continuing; this action must not be automatically replayed."
            self.history.append(interrupted_output(call["call_id"], error))

    def _output(
        self, call: dict, data: dict, snapshot=None, *, action=None, arguments=None, requested="auto", region=None
    ):
        content = [{"type": "input_text", "text": json.dumps(data)}]
        prepared = None
        if snapshot is not None:
            prepared = self.observations.prepare(
                snapshot,
                action=action,
                arguments=arguments,
                status=data["status"],
                requested=requested,
                region=region,
            )
            content.extend(prepared.content())
        self.history.append({"type": "function_call_output", "call_id": call["call_id"], "output": content})
        self.trace.event("tool_result", call_id=call["call_id"], name=call["name"], **data)
        if snapshot is not None:
            self.trace.observation(snapshot, prepared)
        return prepared

    def _dispatch(self, call: dict, emit: Callable[[str], None]) -> AgentOutcome | None:
        try:
            args = parse_arguments(call["name"], call["arguments"], self.config.observation_mode)
        except (ValueError, TypeError) as exc:
            self._output(call, {"status": "invalid_arguments", "error": str(exc), "executed": False})
            return None
        name = call["name"]
        if name == "ask_user" and self.config.ask_user_reply is not None:
            self._output(call, {"status": "answered", "answer": self.config.ask_user_reply})
            return None
        if name == "ask_user":
            self._output(call, {"status": "awaiting_user"})
            return AgentOutcome("awaiting_user", args["question"])
        if name == "finish":
            self._output(call, {"status": args["status"]})
            return AgentOutcome(args["status"], args["message"])
        emit(f"[action] {name}")
        started = time.monotonic()
        if name == "request_observation":
            requested = args["detail"]
        elif name == "observe":
            requested = "full"
        else:
            requested = "auto"
        if name == "fill_form":
            result = self.session.tools.fill_form(
                **args,
                deadline=self.deadline,
                emit_step=lambda data: self.trace.event("batch_action", call_id=call["call_id"], **data),
            )
        elif name in {"request_observation", "inspect_region"}:
            result = self.session.tools.execute("observe")
        else:
            result = self.session.tools.execute(name, **args)
        if result.observation is None:
            # Supply a fresh view for recovery, without repeating the failed action.
            refreshed = self.session.tools.execute("observe")
            result.observation = refreshed.observation
        region = args if name == "inspect_region" and result.observation is not None else None
        if region is not None:
            try:
                inspection_region(region, result.observation.viewport)
            except ValueError as exc:
                region = None
                result.status, result.error = "invalid_arguments", str(exc)
        prepared = self._output(
            call,
            {
                "status": result.status,
                **({"steps": result.steps} if result.steps else {}),
                "executed": result.executed,
                "error": result.error,
                "latency_seconds": time.monotonic() - started,
            },
            result.observation,
            action=name,
            arguments=args,
            requested=requested,
            region=region,
        )
        emit(f"[result] {result.status}")
        if prepared is not None:
            emit(f"[observation] {prepared.data['level']} ({len(prepared.images)} images)")
        return None

    def _compact_if_needed(self, deadline, emit):
        threshold = self.config.compact_after_tokens
        if not threshold or self.compaction_disabled or self.context_tokens < max(threshold, self.compaction_floor):
            return
        if self._unanswered_calls():
            raise ModelError("Cannot compact history with unanswered tool calls.")
        emit("[memory] Compacting task history")
        started = time.monotonic()
        try:
            compacted = self.model.compact(self.history, timeout=min(self.config.api_timeout, deadline - started))
        except ModelError:
            self.compaction_disabled = True
            self.trace.event("compaction_failed")
            emit("[memory] Compaction failed; keeping history. Automatic compaction disabled until /new.")
            return
        usage = compacted.get("usage") or {}
        self.total_tokens += usage.get("total_tokens", 0)
        self.total_cost += usage_cost(usage)
        output = compacted.get("output")
        if not isinstance(output, list) or not output or not any(i.get("type") == "compaction" for i in output):
            self.compaction_disabled = True
            self.trace.event("compaction_failed", reason="invalid_output", usage=usage)
            emit("[memory] Invalid compaction response; keeping history.")
            return
        # Keep the provider's complete replacement window, including retained messages.
        self.history = list(output)
        self.compaction_rebase_pending = True
        before_tokens = self.context_tokens
        self.context_tokens = 0
        # Avoid compacting every turn if the provider retains a large baseline.
        self.compaction_floor = max(threshold, (usage.get("output_tokens") or 0) + threshold // 2)
        self.observations.reset()
        self.trace.event(
            "compaction",
            usage=usage,
            total_tokens=self.total_tokens,
            context_tokens_before=before_tokens,
            next_compaction_threshold=self.compaction_floor,
            latency_seconds=time.monotonic() - started,
        )
        fresh = self.session.tools.execute("observe")
        if fresh.observation is None:
            raise ObservationError("History compacted, but browser refresh failed; send a follow-up to retry.")
        prepared = self.observations.prepare(fresh.observation, force_full=True)
        self.history.append({"role": "user", "content": prepared.content()})
        self.trace.observation(fresh.observation, prepared)
        emit("[memory] Task history compacted; fresh browser baseline supplied")

    def _run(self, message: str, emit: Callable[[str], None]) -> AgentOutcome:
        deadline = time.monotonic() + self.config.max_seconds
        self.deadline = deadline
        if self._over_cost():
            return AgentOutcome("over_budget", "Task spending cap reached. Use /new to start a fresh task.")
        self.trace.event("user", message=message)
        initial = self.session.tools.execute("observe")
        if initial.observation is None:
            return AgentOutcome("error", f"Could not observe the browser: {initial.error}")
        prepared = self.observations.prepare(initial.observation, force_full=True)
        self.trace.observation(initial.observation, prepared)
        emit(f"[observation] {prepared.data['level']} ({len(prepared.images)} images)")
        self.history.append(
            {
                "role": "user",
                "content": [{"type": "input_text", "text": message}] + prepared.content(),
            }
        )
        for step in range(1, self.config.max_steps + 1):
            stop = self._budget_outcome(deadline, "before the next model request")
            if stop is not None:
                return stop
            self._compact_if_needed(deadline, emit)
            stop = self._budget_outcome(deadline, "during compaction")
            if stop is not None:
                return stop
            remaining = deadline - time.monotonic()
            emit(f"[model] Step {step}/{self.config.max_steps}")
            started = time.monotonic()
            response = self.model.respond(
                self.history,
                timeout=min(self.config.api_timeout, remaining),
                max_output_tokens=self.config.max_output_tokens,
            )
            usage = response.get("usage") or {}
            self.total_tokens += usage.get("total_tokens", 0)
            self.total_cost += usage_cost(usage)
            self.context_tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            if self.compaction_rebase_pending:
                self.compaction_floor = max(
                    self.config.compact_after_tokens,
                    self.context_tokens + self.config.compact_after_tokens // 2,
                )
                self.compaction_rebase_pending = False
            emit(
                f"[tokens] Context {self.context_tokens:,}; cumulative {self.total_tokens:,}; "
                f"cost ${self.total_cost:.2f}/${self.config.max_cost_usd:.2f}"
            )
            outputs = response.get("output", [])
            calls = [item for item in outputs if item.get("type") == "function_call"]
            text = response_text(outputs)
            self.trace.event(
                "response",
                response_id=response.get("id"),
                status=response.get("status"),
                usage=usage,
                total_tokens=self.total_tokens,
                total_cost_usd=self.total_cost,
                latency_seconds=time.monotonic() - started,
                text=text,
                calls=calls,
            )
            if response.get("status") != "completed":
                return AgentOutcome(
                    "error", "The model response was incomplete or failed; no returned actions were run."
                )
            # Preserve all output items, including encrypted reasoning needed by the next request.
            self.history.extend(outputs)
            if not calls:
                if text:
                    return AgentOutcome("reply", text)
                return AgentOutcome("error", "The model returned no action or user-facing reply.")
            if len(calls) != 1:
                for call in calls:
                    self._output(
                        call,
                        {
                            "status": "rejected",
                            "error": "Request exactly one tool per response.",
                            "executed": False,
                        },
                    )
                continue
            call = calls[0]
            stop = self._budget_outcome(deadline, "before the next action")
            if stop is not None:
                self._output(call, {"status": "cancelled", "error": stop.message, "executed": False})
                return stop
            history_size = len(self.history)
            try:
                outcome = self._dispatch(call, emit)
            except BaseException:
                # A follow-up must never replay an action or leave an unmatched tool call.
                if len(self.history) == history_size:
                    error = "Execution interrupted. Observe before deciding what to do next."
                    self.history.append(interrupted_output(call["call_id"], error))
                raise
            if outcome is not None:
                return outcome
        return AgentOutcome("limit", "Step limit reached. Browser remains open; send a follow-up to continue.")

    def run(self, message: str, emit: Callable[[str], None] = print) -> AgentOutcome:
        try:
            outcome = self._run(message, emit)
        except KeyboardInterrupt:
            self.observations.reset()
            self._repair_pending_calls()
            self.trace.event("interrupted")
            raise
        except ModelError as exc:
            outcome = AgentOutcome("error", str(exc))
        except ObservationError as exc:
            self._repair_pending_calls()
            self.observations.reset()
            outcome = AgentOutcome("error", str(exc))
        except BaseException:
            self.observations.reset()
            self._repair_pending_calls()
            raise
        self.trace.event("pause", status=outcome.status, message=outcome.message)
        return outcome


def create_agent(session: BrowserSession, config: AgentConfig | None = None) -> Agent:
    config = config or AgentConfig()
    model = OpenAIModel(config)
    try:
        return Agent(session, model, config)
    except BaseException:
        model.close()
        raise
