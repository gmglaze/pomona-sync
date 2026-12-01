"""The kinds of job. A device kind is a DeviceJob (jobs/pipeline.py) that only plans and verifies; a local kind
(no iPod) is a function of the manager and the job that returns the job's result."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from ..pipeline import DeviceJob
from . import (
    audit,
    explicit,
    explicit_setup,
    fix_covers,
    flag_explicit,
    keep,
    preview,
    refresh,
    remove,
    renumber,
    replace,
    send,
    unzip,
    wifi,
)

if TYPE_CHECKING:
    from ..manager import Manager
    from ..model import Job

DEVICE: dict[str, type[DeviceJob]] = {  # kind -> DeviceJob subclass
    "fix_covers": fix_covers.FixCovers,
    "flag_explicit": flag_explicit.FlagExplicit,
    "refresh": refresh.Refresh,
    "remove": remove.Remove,
    "renumber": renumber.Renumber,
    "replace": replace.Replace,
    "send": send.Send,
    "wifi": wifi.Wifi,
}
LOCAL: dict[str, Callable[[Manager, Job], dict[str, object]]] = {  # kind -> function(manager, job) -> result
    "audit": audit.run,
    "explicit_clean": explicit.clean,
    "explicit_mark": explicit.mark,
    "explicit_scan": explicit.scan,
    "explicit_remove_worker": explicit_setup.remove,
    "explicit_setup": explicit_setup.run,
    "keep": keep.run,
    "preview": preview.run,
    "unzip": unzip.run,
}
