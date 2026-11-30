"""One run of Set up audio scan: the folder, the seams, how to report progress and notice a cancel, the settings as
they were when it started, and what the user asked for."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from ..explicit import worker
from .errors import Cancelled
from .layout import Layout
from .seams import Seams


@dataclass
class Ctx:
    layout: Layout
    say: Callable[[str], object]
    cancelled: Callable[[], bool] = lambda: False
    seams: Seams = field(default_factory=Seams)
    settings: Mapping[str, object] = field(default_factory=dict)
    python: str = ""  # a Python 3.14 the user named to start from; empty: find one
    replace: bool = False  # the user agreed to switch Settings from their own worker to Pomona's

    def check(self) -> None:
        if self.cancelled():
            raise Cancelled()

    def env(self) -> dict[str, str]:
        """A child program's environment: the app's, without what would make another Python load the app's modules."""
        return worker.child_env(self.seams.environ)
