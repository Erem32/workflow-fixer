"""The shape of a parsed workflow file: Workflow, Job, Step, Trigger.

Like everything in `models`, this imports nothing from the rest of the project
and does no I/O (no files, no network), so it stays easy to read and easy to test.
"""

from dataclasses import dataclass, field

# GitHub allows `permissions` to be a string ("read-all", "write-all"),
# a mapping ({"contents": "read"}), or to be left out entirely (None).
Permissions = str | dict[str, str] | None


@dataclass(frozen=True)
class Trigger:
    """One event that starts the workflow, e.g. `push` or `pull_request_target`."""

    event: str
    # The event's own settings, e.g. {"branches": ["main"]}. Empty when there are none.
    config: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Step:
    """One step inside a job. A step either `uses` an action or `run`s a shell script."""

    index: int  # 1-based position inside the job, so reports match what people count
    name: str | None = None
    uses: str | None = None  # e.g. "actions/checkout@v4"
    run: str | None = None  # the shell script, exactly as written
    with_: dict[str, str] = field(default_factory=dict)  # `with:` inputs (`with` is a keyword)
    env: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        """A short human-readable description for reports."""
        if self.name:
            return self.name
        if self.uses:
            return self.uses
        if self.run:
            first_line = self.run.strip().splitlines()[0] if self.run.strip() else ""
            return f"run: {first_line}"
        return f"step {self.index}"


@dataclass(frozen=True)
class Job:
    """One job. Jobs run on separate machines and can depend on each other via `needs`."""

    id: str  # the key under `jobs:`, e.g. "build"
    name: str | None = None
    runs_on: str | None = None
    permissions: Permissions = None
    needs: tuple[str, ...] = ()
    condition: str | None = None  # the job's `if:` expression
    env: dict[str, str] = field(default_factory=dict)
    steps: tuple[Step, ...] = ()
    uses: str | None = None  # set when the job calls a reusable workflow instead of having steps


@dataclass(frozen=True)
class Workflow:
    """A parsed workflow file: what starts it, its default permissions and its jobs."""

    path: str
    name: str | None
    triggers: tuple[Trigger, ...]
    permissions: Permissions
    env: dict[str, str]
    jobs: tuple[Job, ...]

    def trigger_events(self) -> list[str]:
        return [trigger.event for trigger in self.triggers]
