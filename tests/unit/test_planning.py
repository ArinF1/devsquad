import pytest
from pydantic import ValidationError

from devsquad.agents.base import InvalidPlan
from devsquad.agents.team import DesignInput
from devsquad.config.settings import ContextPolicy, Role, Settings
from devsquad.models.architecture import PlannedArchitecture, TicketPlan
from devsquad.models.task import Backlog
from devsquad.models.telemetry import Selection
from devsquad.orchestration.graph import manifest
from devsquad.orchestration.planning import validate_dependencies, validate_plan
from devsquad.orchestration.state import Run
from devsquad.providers.base import Request
from devsquad.providers.mock import Mock
from devsquad.tools.workspace import Workspace


@pytest.fixture
def planning(tmp_path):
    workspace = Workspace(tmp_path)
    visible = {"source.py": "# public", "tests/test_existing.py": "# test"}
    context = DesignInput(tickets=[], repository=visible, allow_edits=True)
    request = Request(
        role=Role.PRODUCT, instructions="", context=context, output_schema={}
    )
    client = Mock()
    ticket = Backlog.model_validate_json(client.generate(request)).tickets[0]
    context.tickets = [ticket]
    request.role = Role.ARCHITECT
    design = PlannedArchitecture.model_validate_json(client.generate(request))
    state = Run(
        request="demo",
        workflow=Settings().workflow,
        providers=Settings().providers(),
        tickets=[ticket],
        allow_edits=True,
        manifest=manifest(visible | {"omitted.py": "# private"}),
    )

    def check():
        validate_plan(design, state, visible, workspace)

    check()
    return state, design, check


@pytest.mark.parametrize(
    "change",
    [
        {"ticket": "unknown"},
        {"requires": ["unknown"]},
        {"steps": []},
        {"verify": []},
        {"verify": ["one", "two"]},
        {"evidence": ["omitted.py"]},
        {"evidence": ["missing"]},
        {"evidence": ["source.py", "source.py"]},
        {"edit": ["omitted.py"]},
        {"reuse": ["missing.py"]},
        {"create": []},
        {"tests": []},
        {"create": ["source.py"]},
        {"create": ["omitted.py"]},
        {"create": ["SOURCE.py"]},
        {"create": ["one.py", "ONE.py"]},
        {"create": ["one.py", "one.py/two.py"]},
        {"create": ["../x.py"]},
        {"create": ["secrets.py"]},
        {"edit": ["tests/test_existing.py"]},
        {"tests": ["source.py"]},
        {"tests": ["tests/test_existing.py"]},
        {"feasibility": "blocked"},
        {"reuse": ["squad_demo.py"]},
    ],
)
def test_impossible_or_contradictory_plan(planning, change):
    _, design, check = planning
    design.plans[0] = TicketPlan.model_validate(design.plans[0].model_dump() | change)
    with pytest.raises(InvalidPlan):
        check()


def test_plan_schema_and_order(planning):
    state, design, check = planning
    plan = design.plans[0]
    for update in (
        {"requires": None},
        {"unexpected": "x"},
        {"constraints": " "},
        {"feasibility": "proved"},
    ):
        with pytest.raises(ValidationError):
            TicketPlan.model_validate(plan.model_dump() | update)
    with pytest.raises(ValidationError):
        PlannedArchitecture.model_validate(design.model_dump(exclude={"plans"}))
    design.plans.append(plan)
    with pytest.raises(InvalidPlan, match="exactly one"):
        check()
    second = state.current.model_copy(update={"id": "next"})
    state.tickets.append(second)
    design.plans[1] = plan.model_copy(
        update={
            "ticket": "next",
            "create": [],
            "edit": ["squad_demo.py"],
            "tests": ["tests/test_next.py"],
        }
    )
    with pytest.raises(InvalidPlan, match="overlapping"):
        check()
    second.dependencies = [state.current.id]
    design.plans[1].requires = second.dependencies
    check()
    second.dependencies.append(state.current.id)
    with pytest.raises(InvalidPlan, match="only once"):
        validate_dependencies(Backlog(tickets=state.tickets))


def test_existing_excluded_target_is_not_a_creation(planning, tmp_path):
    _, _, check = planning
    (tmp_path / "squad_demo.py").write_bytes(b"\xff")
    with pytest.raises(InvalidPlan, match="unprotected"):
        check()


@pytest.mark.parametrize("reason", ["plan", "prerequisite"])
def test_mandatory_evidence_cannot_be_omitted_or_backdated(reason):
    with pytest.raises(ValidationError):
        Selection(
            policy=ContextPolicy(max_bytes=500),
            full_context_bytes=600,
            required_files=0,
            included={},
            omitted={reason: 1},
        )
    with pytest.raises(ValidationError):
        Selection(
            policy=ContextPolicy(max_bytes=500, version=1),
            full_context_bytes=600,
            required_files=1,
            included={reason: 1},
            omitted={},
        )
