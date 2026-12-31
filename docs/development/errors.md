[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Errors

# Errors

**Applies to:** all robots, Classic and Prime

## How it works

An error is either part of an operation or a fault of ours. The cloud that does not answer belongs to
a cloud call, a full disk to saving. Such an error is caught by name where the call is made, and the
code there knows what follows: the old value stays, the picture is left out, the next reading tries
again.

Any other error is a mistake in the code. It is not caught, unless it would take something down that
has nothing to do with it. There it is caught by `except Exception` and logged as an error, with its
traceback.

## Before you change something

| You want to … | Look at | Tests |
|---|---|---|
| catch an error of a cloud call, a file or foreign data | `CLOUD_ERRORS`, `STORE_ERRORS`, `FORM_ERRORS`, `RESTORE_ERRORS` in `expected_errors.py` | `test_expected_errors.py` |
| keep a mistake from spreading | `log_unexpected` in `expected_errors.py` | `test_expected_errors.py` |
| count failures of the same place | `record_failure` in `structural_failures.py` | `test_structural_failures.py` |
| change what the check accepts | the check for silent handlers, among the repository checks | `test_guards_can_fail.py` |

## What is caught

| Name | Raised by |
|---|---|
| `CLOUD_ERRORS` | a call to iRobot's cloud, through roombapy-prime or directly. An answer of an unexpected form is a `CloudError` there too, so a caller needs no second list. |
| `STORE_ERRORS` | reading or writing a file of Home Assistant's storage |
| `FORM_ERRORS` | taking data apart that comes from outside or from an older version |
| `RESTORE_ERRORS` | both at once: loading a stored file and reading its content |

`FORM_ERRORS` are also what a mistake of ours raises. They are caught only around the lines that take
the foreign data apart, never around a whole function.

A coordinator's `async_refresh` raises nothing: it keeps the failure in `last_update_success`. A
handler around it would never run, and what follows it must not count as a success.

**Code:** [`expected_errors.py`](../../custom_components/roomba_plus/expected_errors.py).

## Where everything is caught

A mistake must not cross these borders:

- **one of many**: a listener, a store at unload or a repair check that fails must not keep the others
  from running;
- **a loop that runs for as long as the entry does**: it would end without anyone noticing;
- **setting up**: an optional part must not cost the robot;
- **the diagnostics**: they are downloaded because something is wrong, so a file that failed says what
  failed, and where.

`log_unexpected` logs there: as an error with its traceback the first time, at debug level after that,
so that a loop does not fill the log.

A debug line is not enough. Broad handlers with one hid that the dock buttons read a field no robot
has: every look at it failed, and the buttons were usable during a mission.

A repository check refuses a broad handler that is quiet.
