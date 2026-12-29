"""Recognize heavy builds: Xcode packaging and Release work, and the two policy pattern lists.

Contract stub: nothing is heavy.
"""
from collections import namedtuple

XCODE, HEAVY_PATTERN, RELEASE_PATTERN = "xcode", "heavy-pattern", "release-pattern"

# `reason` is None or one of the three above. `is_test` tells whether the command has an explicit Xcode test action.
Heavy = namedtuple("Heavy", "reason is_test")


def recognize(raw_segment, tokens, policy):
    return Heavy(None, False)
