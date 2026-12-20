"""Cooperative cancellation for organization jobs."""


class JobCancelled(Exception):
    pass


def check_cancelled(cancelled=None):
    if cancelled and cancelled():
        raise JobCancelled("Job stopped by user")
