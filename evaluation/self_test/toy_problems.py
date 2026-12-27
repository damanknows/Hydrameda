"""Five self-written toy problems in HumanEval format.

Used ONLY to develop and smoke-test the prompts and parsers (protocol section 5) and for the speed test
(section 9). Never mixed into results.
"""
from __future__ import annotations

from typing import Any

TOYS: dict[str, dict[str, Any]] = {
    "Toy/0": {
        "task_id": "Toy/0", "entry_point": "count_vowels",
        "prompt": 'def count_vowels(s: str) -> int:\n    """Return how many characters of s are vowels (a, e, i, o, u),\n'
                  '    ignoring case.\n    >>> count_vowels("Hello")\n    2\n    >>> count_vowels("xyz")\n    0\n    """\n',
        "canonical_solution": "    return sum(1 for c in s.lower() if c in 'aeiou')\n",
        "test": "def check(candidate):\n    assert candidate('Hello') == 2\n    assert candidate('AEIOU') == 5\n"
                "    assert candidate('') == 0\n    assert candidate('rhythm') == 0\n",
    },
    "Toy/1": {
        "task_id": "Toy/1", "entry_point": "clamp",
        "prompt": 'def clamp(x: int, lo: int, hi: int) -> int:\n    """Return x limited to the closed range [lo, hi]. Assume lo <= hi.\n'
                  '    >>> clamp(5, 0, 3)\n    3\n    >>> clamp(-1, 0, 3)\n    0\n    """\n',
        "canonical_solution": "    return max(lo, min(x, hi))\n",
        "test": "def check(candidate):\n    assert candidate(5, 0, 3) == 3\n    assert candidate(-1, 0, 3) == 0\n"
                "    assert candidate(2, 0, 3) == 2\n    assert candidate(3, 3, 3) == 3\n",
    },
    "Toy/2": {
        "task_id": "Toy/2", "entry_point": "second_largest",
        "prompt": 'from typing import List, Optional\n\n\ndef second_largest(nums: List[int]) -> Optional[int]:\n'
                  '    """Return the second largest DISTINCT value in nums, or None if there is none.\n'
                  '    >>> second_largest([3, 1, 3, 2])\n    2\n    >>> second_largest([7, 7])\n    \n    """\n',
        "canonical_solution": "    vals = sorted(set(nums))\n    return vals[-2] if len(vals) >= 2 else None\n",
        "test": "def check(candidate):\n    assert candidate([3, 1, 3, 2]) == 2\n    assert candidate([7, 7]) is None\n"
                "    assert candidate([]) is None\n    assert candidate([-1, -5]) == -5\n",
    },
    "Toy/3": {
        "task_id": "Toy/3", "entry_point": "run_lengths",
        "prompt": 'from typing import List, Tuple\n\n\ndef run_lengths(s: str) -> List[Tuple[str, int]]:\n'
                  '    """Split s into runs of equal characters and return (character, run length) pairs in order.\n'
                  '    >>> run_lengths("aaab")\n    [(\'a\', 3), (\'b\', 1)]\n    >>> run_lengths("")\n    []\n    """\n',
        "canonical_solution": "    out = []\n    for c in s:\n        if out and out[-1][0] == c:\n            out[-1] = (c, out[-1][1] + 1)\n"
                              "        else:\n            out.append((c, 1))\n    return out\n",
        "test": "def check(candidate):\n    assert candidate('aaab') == [('a', 3), ('b', 1)]\n    assert candidate('') == []\n"
                "    assert candidate('abba') == [('a', 1), ('b', 2), ('a', 1)]\n",
    },
    "Toy/4": {
        "task_id": "Toy/4", "entry_point": "is_balanced",
        "prompt": 'def is_balanced(s: str) -> bool:\n    """Return True if every bracket in s, of the kinds (), [] and {}, is closed in the\n'
                  '    right order. Other characters are ignored.\n    >>> is_balanced("a(b[c])")\n    True\n'
                  '    >>> is_balanced("(]")\n    False\n    """\n',
        "canonical_solution": "    pairs = {')': '(', ']': '[', '}': '{'}\n    stack = []\n    for c in s:\n        if c in '([{':\n"
                              "            stack.append(c)\n        elif c in pairs:\n            if not stack or stack.pop() != pairs[c]:\n"
                              "                return False\n    return not stack\n",
        "test": "def check(candidate):\n    assert candidate('a(b[c])') is True\n    assert candidate('(]') is False\n"
                "    assert candidate('((') is False\n    assert candidate('') is True\n    assert candidate('}{') is False\n",
    },
}
