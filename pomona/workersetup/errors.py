"""What a step of Set up audio scan raises."""


class SetupError(Exception):
    """A step couldn't be done; the message says why and what to do, in the user's words."""


class Cancelled(Exception):
    """The job was cancelled; what was done so far is kept, and the next run carries on from there."""
