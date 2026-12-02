import inspect
from typing import Any

from app.agents.base import BaseAgent
from app.agents.code_agent import CodeAgent
from app.agents.coding_agent import CodingAgent
from app.agents.development_agent import DevelopmentAgent
from app.agents.docs_agent import DocsAgent
from app.agents.insights_agent import InsightsAgent
from app.agents.language_agent import LanguageCodeAgent, LanguageReportAgent
from app.agents.planning_agent import PlanningAgent
from app.agents.report_agent import ReportAgent
from app.agents.test_agent import TestAgent
from app.languages.base import Detection
from app.languages.detector import detect_language
from app.tools import ToolRegistry, create_default_project_registry


#: Tasks the orchestrator knows how to route. Validating the task before any
#: language detection keeps the historical "No agent available for task"
#: response for unknown tasks.
_KNOWN_TASKS: frozenset[str] = frozenset(
    {
        "code",
        "tests",
        "docs",
        "full_analysis",
        "develop",
        "multi_file_develop",
        "autonomous_develop",
    }
)

#: Tasks handled by the deterministic language agents for non-Python sources.
_LANGUAGE_TASKS: frozenset[str] = frozenset(
    {"code", "tests", "docs", "full_analysis"}
)


def _dependency_value(dependencies: Any, name: str) -> Any:
    if dependencies is None:
        return None
    if isinstance(dependencies, dict):
        return dependencies.get(name)
    return getattr(dependencies, name, None)


def _create_project_tool_registry(dependencies: Any = None) -> Any:
    """Create an approved project registry for one orchestration flow.

    A caller may inject a registry, inject a factory, or inject a project root.
    Without any of these the orchestrator uses an empty registry, since the
    analysis agents (code/tests/docs/report) do not require tools.
    """
    supplied = _dependency_value(dependencies, "tool_registry")
    if supplied is not None:
        return supplied

    factory = _dependency_value(dependencies, "create_tool_registry")
    project_root = _dependency_value(dependencies, "project_root")

    if callable(factory):
        if project_root is not None:
            return factory(project_root=project_root)
        return factory()

    if project_root is not None:
        return create_default_project_registry(project_root)

    return ToolRegistry()


def _construct_agent(agent_type: Any, dependencies: Any, tool_registry: Any) -> Any:
    """Construct an agent while passing only dependencies it declares."""
    try:
        signature = inspect.signature(agent_type)
    except (TypeError, ValueError):
        return agent_type()

    parameters = signature.parameters
    kwargs: dict[str, Any] = {}
    if "tool_registry" in parameters:
        kwargs["tool_registry"] = tool_registry
    if "runtime_dependencies" in parameters:
        kwargs["runtime_dependencies"] = dependencies
    elif "runtime" in parameters:
        kwargs["runtime"] = dependencies
    elif "dependencies" in parameters:
        kwargs["dependencies"] = dependencies
    return agent_type(**kwargs)


class OrchestratorAgent(BaseAgent):
    """Coordinates specialized agents without performing their work."""

    def __init__(
        self,
        insights_agent: InsightsAgent | None = None,
        coding_agent: CodingAgent | None = None,
        development_agent: DevelopmentAgent | None = None,
        planning_agent: PlanningAgent | None = None,
        *,
        tool_registry: Any | None = None,
        runtime_dependencies: Any | None = None,
        runtime: Any | None = None,
        dependencies: Any | None = None,
    ) -> None:
        super().__init__(
            name="orchestrator",
            responsibility="Coordinate and route tasks to specialized agents.",
        )

        injected_runtime = (
            runtime_dependencies
            if runtime_dependencies is not None
            else runtime if runtime is not None else dependencies
        )
        self.runtime_dependencies = injected_runtime
        self._runtime_dependencies = injected_runtime
        self.tool_registry = (
            tool_registry
            if tool_registry is not None
            else _create_project_tool_registry(injected_runtime)
        )
        self._tool_registry = self.tool_registry

        self._agents: dict[str, BaseAgent] = {
            "code": _construct_agent(CodeAgent, injected_runtime, self.tool_registry),
            "tests": _construct_agent(TestAgent, injected_runtime, self.tool_registry),
            "docs": _construct_agent(DocsAgent, injected_runtime, self.tool_registry),
        }

        self._report_agent = _construct_agent(
            ReportAgent, injected_runtime, self.tool_registry
        )
        self._language_agent = _construct_agent(
            LanguageCodeAgent, injected_runtime, self.tool_registry
        )
        self._language_report_agent = _construct_agent(
            LanguageReportAgent, injected_runtime, self.tool_registry
        )
        self._insights_agent = insights_agent
        self._coding_agent = coding_agent
        self._planning_agent = planning_agent
        self._development_agent = development_agent

    @staticmethod
    def _agent_name(agent: Any, fallback: str) -> str:
        return str(getattr(agent, "name", fallback))

    async def execute(self, context: dict[str, Any]) -> dict[str, Any]:
        task = context.get("task")

        if not task:
            return {"agent": self.name, "status": "error", "message": "Task was not provided."}

        # Validate the task before detection: unknown tasks must keep their
        # historical, exact message and never reach a language validator.
        if task not in _KNOWN_TASKS:
            return {"agent": self.name, "status": "error", "message": f"No agent available for task: {task}"}

        if task == "develop":
            return await self._execute_development(context)
        if task == "multi_file_develop":
            return await self._execute_multi_file_development(context)
        if task == "autonomous_develop":
            return await self._execute_autonomous_development(context)

        if task in _LANGUAGE_TASKS:
            detection = self._detection_for(context)
            # Python ``code`` and ``full_analysis`` use the deterministic
            # PythonValidator (via LanguageCodeAgent) as the primary source of
            # findings and score. Python ``tests``/``docs`` keep the legacy
            # agents, while every non-Python task stays on the language agent.
            if detection.language != "python" or task in {"code", "full_analysis"}:
                return await self._execute_language_analysis(context, task, detection)

        selected_agent = self._agents.get(task)
        result = await selected_agent.execute(context)
        return {"agent": self.name, "status": "completed", "delegated_to": selected_agent.name, "result": result}

    @staticmethod
    def _detection_for(context: dict[str, Any]) -> Detection:
        detection = context.get("detection")
        if isinstance(detection, Detection):
            return detection
        source_code = context.get("source_code")
        return detect_language(
            source_code if isinstance(source_code, str) else "",
            path=context.get("file_path"),
            requested=context.get("language"),
        )

    async def _execute_language_analysis(
        self,
        context: dict[str, Any],
        task: str,
        detection: Detection,
    ) -> dict[str, Any]:
        language_context = {**context, "detection": detection}

        if task == "full_analysis" and detection.language == "python":
            return await self._execute_python_language_full_analysis(
                context,
                detection,
            )

        if task == "full_analysis":
            report = await self._language_report_agent.execute(
                {**language_context, "requested_task": "full_analysis"}
            )
            return {
                "agent": self.name,
                "status": "completed",
                "delegated_to": ["language_agent", "language_report_agent"],
                "result": {"report": report},
            }

        if task in ("tests", "docs"):
            language_context["requested_task"] = task

        result = await self._language_agent.execute(language_context)
        return {
            "agent": self.name,
            "status": "completed",
            "delegated_to": ["language_agent"],
            "result": result,
        }

    async def _execute_development(self, context: dict[str, Any]) -> dict[str, Any]:
        if self._coding_agent is None:
            return {"agent": self.name, "status": "error", "message": "Coding agent is not configured."}
        development_task = context.get("development_task")
        file_path = context.get("file_path")
        if not development_task:
            return {"agent": self.name, "status": "error", "message": "Development task was not provided."}
        if not file_path:
            return {"agent": self.name, "status": "error", "message": "Target file was not provided."}
        result = await self._coding_agent.execute({"task": development_task, "file_path": file_path})
        return {"agent": self.name, "status": result["status"], "delegated_to": self._coding_agent.name, "result": result}

    async def _execute_multi_file_development(self, context: dict[str, Any]) -> dict[str, Any]:
        development_goal = context.get("development_goal")
        file_tasks = context.get("file_tasks")
        if not development_goal:
            return {"agent": self.name, "status": "error", "message": "Development goal was not provided."}
        if not file_tasks:
            return {"agent": self.name, "status": "error", "message": "File tasks were not provided."}
        if self._development_agent is None:
            return {"agent": self.name, "status": "error", "message": "Development agent is not configured."}
        result = await self._development_agent.execute({"development_goal": development_goal, "file_tasks": file_tasks})
        return {"agent": self.name, "status": result["status"], "delegated_to": self._agent_name(self._development_agent, "development_agent"), "result": result}

    async def _execute_autonomous_development(self, context: dict[str, Any]) -> dict[str, Any]:
        goal = context.get("development_goal")
        delegated: list[str] = []
        base = {"agent": self.name, "planning_result": None, "development_result": None, "delegated_agents": delegated}
        if not goal:
            return {**base, "status": "error", "message": "Development goal was not provided.", "delegated_to": delegated}
        if self._planning_agent is None:
            return {**base, "status": "error", "message": "Planning agent is not configured.", "delegated_to": "planning_agent"}
        delegated.append(self._agent_name(self._planning_agent, "planning_agent"))
        planning = await self._planning_agent.execute({"development_goal": goal})
        if planning.get("status", "failed") != "completed":
            return {**base, "status": planning.get("status", "failed"), "planning_result": planning, "delegated_to": "planning_agent"}
        tasks = planning.get("file_tasks")
        if not tasks:
            return {**base, "status": "failed", "message": "Planning did not provide validated file tasks.", "planning_result": planning, "delegated_to": "planning_agent"}
        if self._development_agent is None:
            return {**base, "status": "error", "message": "Development agent is not configured.", "planning_result": planning, "delegated_to": "planning_agent"}
        development = await self._development_agent.execute({"development_goal": goal, "file_tasks": tasks})
        delegated.append(self._agent_name(self._development_agent, "development_agent"))
        return {"agent": self.name, "status": development.get("status", "failed"), "planning_result": planning, "development_result": development, "delegated_agents": delegated, "delegated_to": ["planning_agent", "development_agent"]}

    async def _execute_python_language_full_analysis(
        self,
        context: dict[str, Any],
        detection: Detection,
    ) -> dict[str, Any]:
        """Run the Python validator plus the advisory test/docs agents.

        ``code`` is the primary analysis and therefore the only entry the
        ReportAgent uses for ``overall_score``. The test/docs findings are
        recommendations (`TEST-*`/`DOC-*`) and never change that score.
        """
        language_context = {**context, "detection": detection}
        code = await self._language_agent.execute(language_context)
        analyses = {
            "code": code,
            "tests": await self._agents["tests"].execute(context),
            "docs": await self._agents["docs"].execute(context),
        }
        report = await self._report_agent.execute(
            {"project_name": context["project_name"], "analyses": analyses}
        )
        delegated = [self._language_agent.name, "test_agent", "docs_agent", self._report_agent.name]
        result: dict[str, Any] = {"report": report}
        if self._insights_agent is not None:
            result["insights"] = await self._insights_agent.execute({"report": report})
            delegated.append(self._insights_agent.name)
        return {"agent": self.name, "status": "completed", "delegated_to": delegated, "result": result}

    async def _execute_full_analysis(self, context: dict[str, Any]) -> dict[str, Any]:
        """Compatibility entry point for the full-analysis task.

        The public routing now reaches the language pipeline directly; this
        method delegates to it so an internal caller cannot fall back to the
        legacy ``CodeAgent`` for Python.
        """
        detection = self._detection_for(context)
        if detection.language == "python":
            return await self._execute_python_language_full_analysis(
                context,
                detection,
            )
        return await self._execute_language_analysis(
            context,
            "full_analysis",
            detection,
        )
