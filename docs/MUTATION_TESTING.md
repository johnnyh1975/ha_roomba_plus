# Mutation testing

For contributors. The procedure follows aio-syslog-netflow's.

Line and branch coverage say which code the tests run, not whether they
would notice it being wrong. Mutation testing changes the code in small
ways (`<` to `<=`, `+ 1` to `+ 2`, `and` to `or`, a string to another
string) and runs the tests against each change. A change no test
notices, a *surviving mutant*, marks either a missing test or a change
that cannot alter behaviour (an *equivalent mutant*).

Roomba+ has two kinds:

- **The curated probe** (`scripts/mutation_probe.py`): one mutation per
  fixed bug, each with the tests that must catch it. It guards against
  regressions of known faults; every fix adds its mutation.
- **mutmut**: every mutation a tool can make in a module. It finds the
  faults nobody has reported yet. This page is about mutmut.

Its result needs reading, not a pass/fail gate, so it never runs with a
pull request:

- **Every night:** the lines that changed since the last release
  (`.github/workflows/mutation.yml`). The list is in the summary of the
  run, and a gap turns nothing red. "Not measured" at its top names the
  modules whose tests could not run, with the reason: "0 not noticed"
  would say nothing there. Each module runs with its own test
  file only, so look whether another test notices it first.
- **Before a release:** read the list of the last night.
- **By hand, whole:** a module that was rewritten, as below.
- **List every other module in `do_not_mutate`** for the run, and leave
  log messages, error texts and type casts out of the reading: they are
  nearly always equivalent.

## Which survivors get a test

A survivor is a hint, not an order. Since the review of the December
rounds:

- **Name the bug first.** A new test states, in its name or a line of
  its docstring, the realistic fault it catches: a wrong id, key,
  timeout, boundary, type or reason, or a leaked id. If there is none,
  the survivor is noted in the round's pull request with a one-line argument
  (equivalent, text only, debug only) and gets no test.
- **Facts, not prose.** Assert the exception's type and `reason`, and
  the one fact a message carries: the masked id present and the full id
  absent, the number, the key named. No `==` or anchored `match` on a
  whole message or log line. A warning users paste into issues is
  pinned by one stable fragment, in one test.
- **No defaults, no constants of our own.** A parameter's default, a
  cache's last second or a buffer's size is not a test case. Boundaries
  are tested where the limit is external or user-visible: a rate limit,
  the compression-bomb limit, token freshness.
- **Public path and fakes first.** Go through the public API, the
  fakes and `_play` with the recordings (AGENTS.md rule 11). A private
  helper only where no public input reaches the case, and never for a
  branch nothing reaches.
- **Extend, don't duplicate.** Look for a test of the behaviour and add
  a row to its table. A second test is no duplicate when the first
  reaches the code where mutmut cannot see it (through `runpy` or a
  subprocess), or checks within a tolerance what the second checks
  exactly: the recordings allow a recharge two minutes either way, and
  removing the exact test let a minute of 61 seconds through (X409).
- **Build in the test, not at collection.** A parametrize value that
  calls the code under test is computed while the tests are collected,
  before mutmut switches a mutant on; no test then sees that mutant
  (mutmut shows it as having no tests). Pass what builds it instead.
- **Nothing that cannot fail.** No real waits and no ordering by
  `sleep`: wait on a condition. A case about a time zone, locale or
  platform sets it. A kill rate quoted in the results is measured after
  the tests, not estimated.

## Running it

Run it on the current Home Assistant (the second CI version): the
supported minimum lacks parts of the API, `vacuum.Segment` among them,
and what reads them survives there whatever the code does.

```sh
pip install mutmut hypothesis
# For this round only, in pyproject.toml under [tool.mutmut]:
#   do_not_mutate = [every other module, e.g. "custom_components/roomba_plus/callbacks.py", ...]
#   pytest_add_cli_args_test_selection = [the tests that use the module]
mutmut run --max-children 2
mutmut results            # the survivors
mutmut show '<name>'      # what one changes
```

The tests that use a module are the ones that import or set it up:
`grep -l <module> tests/test_*.py`. Every entry setup reaches
`mission_flow.py`, so without the selection each of its mutants ran
thousands of tests.

**Only the changed lines of a large module.** mutmut copies the whole
function for every mutant; with `callbacks.py`, `diagnostics.py` or
`config_flow.py` in the round that made 300 MB of Python, and collecting
the tests alone took five minutes. Work in a copy of the repository and
append `# pragma: no mutate` to every line that did not change since the
last release. That mutates what is new and nothing else.

Settings are under `[tool.mutmut]` in `pyproject.toml`. Two things are
particular to this repository:

- `also_copy` names the files the repository checks among the tests
  read (scripts, docs, release notes); mutmut copies only code and tests
  by itself.
- Tests that read the integration's source text are left out with
  `--ignore` or `--deselect`, because mutmut rewrites that text: the
  curated probe's own check (`tests/test_guards_can_fail.py`), the
  translation checks that find keys in raises (`tests/test_translations.py`)
  and a scan for callers of the map version resolver. To find more, run
  the round's tests once inside `mutants/` before any mutant: every
  failure there is such a test. A file named in the round's test
  selection is collected even when `--ignore` names it: leave it out of
  the selection too.
- mutmut runs the tests twice in one process. Set
  `HYPOTHESIS_PROFILE=mutation`, or a Hypothesis property written as a
  method of a test class fails the second time with "differing
  executors". What a test leaves behind in a module, such as a lock of
  its event loop, fails there too: the test replaces it.

mutmut 3 picks the tests to run per mutant from its own statistics and
has reported mutants as surviving that the full suite kills. Recheck
every survivor against the full suite before acting on it:

```sh
cd mutants && MUTANT_UNDER_TEST='<name>' python -m pytest -q -x -p no:cacheprovider tests
```

Exit code 1 (or a timeout) means the mutant is killed after all.

A survivor that is a real gap gets a test; one that is equivalent gets
a row in the round's pull request, with the reason no test can tell.

## Results

A round's results go into its pull request: how many mutants were killed, and
the survivors with the reason no test can tell. The rounds up to 4.9.1 are in
[the 4.9.2 version of this page](https://github.com/johnnyh1975/ha_roomba_plus/blob/v4.9.2/docs/MUTATION_TESTING.md#results).
