"""The kinds of job. A device kind is a DeviceJob (jobs/pipeline.py) that only plans and verifies; a local kind
(no iPod) is a function of the manager and the job that returns the job's result."""

from . import remove, renumber

DEVICE = {  # kind -> DeviceJob subclass
    "remove": remove.Remove,
    "renumber": renumber.Renumber,
}
LOCAL = {}  # kind -> function(manager, job) -> result
