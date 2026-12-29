"""20 hand-written sample lessons and two related task prompts for each.

Written once, before the retrieval script was run, and not edited after seeing results.
Each lesson describes one bug type. For each lesson there are two task prompts for a *different*
function that is prone to the same bug:

* ``near``: a task a user might plausibly write, in the same domain as the lesson.
* ``far``: same bug type, different domain vocabulary (the lesson's tags mostly do not appear).

No prompt names the bug. A prompt is "related" only through the bug type, which is the case a
memory system has to handle: the user describes the feature, not the mistake they are about to make.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SampleLesson:
    lid: str
    bug_type: str
    title: str
    description: str
    procedure: tuple[str, ...]
    tags: tuple[str, ...]
    near: str
    far: str


LESSONS: tuple[SampleLesson, ...] = (
    SampleLesson(
        "L01", "off_by_one_inclusive_range",
        "Inclusive upper bounds need range(lo, hi + 1)",
        "Functions documented as covering lo..hi inclusive dropped the last value because range() excludes its end.",
        ("Read the docstring for inclusive or exclusive bounds.", "Add a test where the answer is exactly the upper bound."),
        ("range", "bounds", "inclusive", "loop"),
        "Write sum_between(lo, hi) that returns the sum of all integers from lo to hi, both included.",
        "Write pages_to_print(first, last) returning the list of page numbers a printer job covers, first and last pages included.",
    ),
    SampleLesson(
        "L02", "mutable_default_argument",
        "Mutable default arguments are shared between calls",
        "A function with a list default kept items from earlier calls, so the second call returned stale data.",
        ("Use None as the default and create the list inside the function.", "Test two calls in a row."),
        ("default", "argument", "list", "mutable"),
        "Write add_item(item, items=[]) that appends item to items and returns the list.",
        "Write record_visit(page, history) where history is optional and starts empty; return the updated visit history.",
    ),
    SampleLesson(
        "L03", "float_equality",
        "Compare floats with a tolerance, not ==",
        "Equality checks on computed floats failed for values like 0.1 + 0.2.",
        ("Use math.isclose with an explicit tolerance.", "Test a sum that is not exactly representable."),
        ("float", "equality", "tolerance", "isclose"),
        "Write is_total_correct(prices, expected_total) returning True when the float prices add up to expected_total.",
        "Write triangle_is_right(a, b, c) that says whether three side lengths form a right triangle.",
    ),
    SampleLesson(
        "L04", "empty_input",
        "Handle the empty collection before indexing or dividing",
        "Averages and first-element lookups raised ZeroDivisionError or IndexError on empty input.",
        ("Decide what the empty case returns and test it first.", "Never index [0] without a length check."),
        ("empty", "average", "zerodivision", "index"),
        "Write mean(values) returning the arithmetic mean of a list of numbers.",
        "Write busiest_hour(log_entries) that returns the hour with the most entries in a day's log.",
    ),
    SampleLesson(
        "L05", "falsy_vs_none",
        "Test for None explicitly; 0 and empty string are valid values",
        "`if not value` treated 0, '' and [] as missing and replaced them with defaults.",
        ("Use `is None` when only None means missing.", "Test with 0 and empty string inputs."),
        ("none", "falsy", "default", "zero"),
        "Write get_setting(config, key, default) returning config[key] when the key is set, else default.",
        "Write discount_or_default(order) that uses order.discount if the customer gave one, otherwise 5 percent.",
    ),
    SampleLesson(
        "L06", "mutate_while_iterating",
        "Do not remove items from a list or dict while iterating over it",
        "Removing elements inside a for loop skipped neighbours and raised RuntimeError for dicts.",
        ("Build a new collection, or iterate over a copy.", "Test with two adjacent items that must both be removed."),
        ("iterate", "remove", "mutation", "loop"),
        "Write remove_negatives(nums) that removes every negative number from the list in place and returns it.",
        "Write expire_sessions(sessions, now) that deletes every session whose expiry is before now from the sessions dict.",
    ),
    SampleLesson(
        "L07", "case_insensitive_compare",
        "Case-insensitive comparison needs casefold on both sides",
        "Lookups lowered only one side, or used lower() where casefold() was required, and missed matches.",
        ("Normalise both operands with casefold().", "Test mixed-case input and the German sharp s."),
        ("case", "insensitive", "casefold", "string"),
        "Write contains_word(text, word) that reports whether word occurs in text, ignoring case.",
        "Write find_user(users, username) where usernames are unique regardless of capitalisation.",
    ),
    SampleLesson(
        "L08", "integer_division",
        "Use // only when truncation is wanted; check negative operands",
        "Midpoint and bucket computations used / and produced floats, or // and rounded negatives the wrong way.",
        ("State the rounding rule for negatives.", "Test negative inputs."),
        ("division", "integer", "floor", "rounding"),
        "Write bucket_index(value, width) that returns which bucket of the given width an integer value falls into.",
        "Write minutes_to_hours_label(minutes) that formats a signed duration like '-1h 30m'.",
    ),
    SampleLesson(
        "L09", "recursion_base_case",
        "Every recursive function needs a reachable base case for the smallest input",
        "A recursive function missed the n == 0 or empty case and hit RecursionError.",
        ("Write the base case first.", "Test the smallest input."),
        ("recursion", "base", "case", "recursive"),
        "Write a recursive flatten(nested) that turns a nested list into a flat list.",
        "Write count_paths(grid) giving the number of ways to walk from the top-left to the bottom-right corner moving only right or down.",
    ),
    SampleLesson(
        "L10", "regex_anchoring",
        "Validation regexes must be anchored with fullmatch",
        "re.match or re.search accepted strings with trailing junk, so invalid input passed validation.",
        ("Use re.fullmatch for validation.", "Test valid text followed by extra characters."),
        ("regex", "validation", "fullmatch", "anchor"),
        "Write is_valid_hex_color(s) using a regular expression to accept strings like '#a1b2c3'.",
        "Write is_valid_postcode(code) that accepts exactly five digits.",
    ),
    SampleLesson(
        "L11", "naive_datetime",
        "Do not mix naive and timezone-aware datetimes",
        "Comparing an aware timestamp with datetime.now() raised TypeError or was off by the UTC offset.",
        ("Use timezone-aware datetimes in UTC throughout.", "Test across a DST boundary."),
        ("datetime", "timezone", "utc", "naive"),
        "Write is_expired(expiry_iso) that takes an ISO-8601 timestamp with offset and says whether it is in the past.",
        "Write hours_until_meeting(meeting_time_string) for a calendar entry such as '2027-03-28T09:00+01:00'.",
    ),
    SampleLesson(
        "L12", "path_traversal",
        "Resolve user-supplied paths and check they stay under the base directory",
        "Joining a base directory with a user filename allowed '../' to escape the base directory.",
        ("Resolve the joined path and check it is relative to the resolved base.", "Test '../etc/passwd'."),
        ("path", "traversal", "directory", "security"),
        "Write read_upload(base_dir, filename) that returns the contents of a user-uploaded file in base_dir.",
        "Write serve_static(request_name) for a tiny web server that returns files from its public folder.",
    ),
    SampleLesson(
        "L13", "shell_injection",
        "Pass argument lists to subprocess, never a formatted shell string",
        "subprocess with shell=True and an f-string let input like '; rm -rf' run extra commands.",
        ("Use a list of arguments and shell=False.", "Test an argument containing a semicolon."),
        ("subprocess", "shell", "injection", "command"),
        "Write ping_host(host) that runs the system ping command once for the given host and returns its exit code.",
        "Write compress_folder(folder_name) that calls tar to make an archive named after the folder.",
    ),
    SampleLesson(
        "L14", "shallow_copy",
        "Copying nested structures needs deepcopy",
        "list.copy() or dict(...) kept inner lists shared, so editing the copy changed the original.",
        ("Use copy.deepcopy for nested data.", "Test that editing a nested element of the copy leaves the original unchanged."),
        ("copy", "deepcopy", "nested", "shallow"),
        "Write clone_matrix(matrix) returning an independent copy of a list of lists.",
        "Write fork_game_state(state) so a game AI can try moves on a copy of the board without changing the real one.",
    ),
    SampleLesson(
        "L15", "negative_modulo",
        "Python % follows the sign of the divisor; check wrap-around code with negatives",
        "Wrap-around index code assumed C-style remainder and was wrong for negative steps.",
        ("Decide the wanted range for negative inputs.", "Test negative offsets larger than the length."),
        ("modulo", "negative", "wrap", "index"),
        "Write rotate_index(i, n) that wraps any integer index, including negative ones, into 0..n-1.",
        "Write caesar_shift(text, shift) that shifts letters by any amount, including backwards.",
    ),
    SampleLesson(
        "L16", "leap_year_rule",
        "Leap years: divisible by 4, except centuries, except every 400 years",
        "A date helper treated 1900 as a leap year and 2000 as not.",
        ("Implement all three rules.", "Test 1900, 2000, 2024 and 2023."),
        ("leap", "year", "calendar", "date"),
        "Write is_leap_year(year) for the Gregorian calendar.",
        "Write days_in_february(y) used by a payroll system.",
    ),
    SampleLesson(
        "L17", "split_whitespace",
        "str.split(' ') keeps empty strings; use split() for runs of whitespace",
        "Word counts were too high because consecutive spaces produced empty tokens.",
        ("Use split() with no argument for words.", "Test double spaces and leading spaces."),
        ("split", "whitespace", "tokens", "string"),
        "Write word_count(sentence) returning how many words a sentence has.",
        "Write parse_command_line(line) that turns '  move   north 3 ' into ['move', 'north', '3'].",
    ),
    SampleLesson(
        "L18", "bankers_rounding",
        "round() uses banker's rounding; use Decimal for half-up money rounding",
        "round(2.5) returned 2 and currency totals were off by a cent.",
        ("Use decimal.Decimal with ROUND_HALF_UP for money.", "Test values ending in exactly .5."),
        ("round", "rounding", "decimal", "money"),
        "Write round_price(amount) that rounds a price to two decimal places, halves rounding up.",
        "Write grade_to_int(score) for a school where a score of 84.5 becomes 85.",
    ),
    SampleLesson(
        "L19", "unstable_sort_key",
        "Sort with a full key; ties need a secondary key to be deterministic",
        "Leaderboards ordered by score alone put tied players in input order, which the tests did not expect.",
        ("State the tie-break rule.", "Sort with a tuple key, e.g. (-score, name)."),
        ("sort", "key", "tie", "order"),
        "Write leaderboard(players) sorted by score descending, ties broken by name.",
        "Write next_patients(queue) ordering patients by urgency, earliest arrival first within the same urgency.",
    ),
    SampleLesson(
        "L20", "unclosed_file",
        "Open files with a context manager",
        "Files opened without `with` were left open and writes were lost when an exception occurred.",
        ("Use `with open(...)` for every file.", "Test that the file content is complete after an error in the loop."),
        ("file", "open", "context", "with"),
        "Write append_log_line(path, line) that adds one line to a log file.",
        "Write export_report(rows, destination) that writes a CSV report and must not leave a partial report behind.",
    ),
)

assert len(LESSONS) == 20
assert len({l.lid for l in LESSONS}) == 20
