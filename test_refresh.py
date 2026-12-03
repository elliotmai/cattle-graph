"""refresh.top_number: the look-ahead starts at the breed's real top."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "deploy"))
from refresh import top_number  # noqa: E402

dense = list(range(48566, 570951, 2))
assert top_number(dense + [42280892]) == 570950, "one stray number is ignored"
assert top_number(dense + [42280892, 43000001]) == 570950, "a few strays too"
assert top_number(dense) == 570950
assert top_number([]) == 0
# A real block of numbers above a gap is a new series, not strays.
series = dense + list(range(900000, 901000))
assert top_number(series) == 900999
print("test_refresh: ok")
