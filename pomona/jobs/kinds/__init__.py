"""The kinds of job. A device kind is a DeviceJob (jobs/pipeline.py) that only plans and verifies; a local kind
(no iPod) is a function of the manager and the job that returns the job's result."""

from . import audit, fix_covers, flag_explicit, preview, refresh, remove, renumber, replace, send

DEVICE = {  # kind -> DeviceJob subclass
    "fix_covers": fix_covers.FixCovers,
    "flag_explicit": flag_explicit.FlagExplicit,
    "refresh": refresh.Refresh,
    "remove": remove.Remove,
    "renumber": renumber.Renumber,
    "replace": replace.Replace,
    "send": send.Send,
}
LOCAL = {  # kind -> function(manager, job) -> result
    "audit": audit.run,
    "preview": preview.run,
}
