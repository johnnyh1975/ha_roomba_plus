[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › The iRobot account

# The iRobot account

How robots share a login, what happens when iRobot rejects one, and where a robot's local password comes from.

**Applies to:** all robots with an iRobot account. What the login sends is described in roombapy-prime, in
[docs/protocol](https://github.com/johnnyh1975/roombapy-prime/tree/main/docs/protocol).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know when a login is made | [One login for all robots](#one-login-for-all-robots) |
| know what a rejected login does | [As few logins as possible](#as-few-logins-as-possible) |
| know what a robot does that rejects its password | [A new local password comes from the account](#a-new-local-password-comes-from-the-account) |

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| who shares a login, and for how long | `async_acquire`, `async_release`, `async_offer` in [`cloud_account.py`](../../custom_components/roomba_plus/cloud_account.py) | [`test_cloud_account.py`](../../tests/test_cloud_account.py) |
| when a local robot's entry logs in again | `_async_ensure_api`, `_hold_logins` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py) | [`test_cloud_coordinator.py`](../../tests/test_cloud_coordinator.py) |
| what the user reads | `translation_key`, `flow_error` in [`cloud_errors.py`](../../custom_components/roomba_plus/cloud_errors.py) | [`test_cloud_errors.py`](../../tests/test_cloud_errors.py) |
| what happens to a rejected local password | `async_password_from_account`, `async_watch` in [`local_password.py`](../../custom_components/roomba_plus/local_password.py) | [`test_local_password.py`](../../tests/test_local_password.py) |

## One login for all robots

iRobot limits how many sessions an account may have, and locks it after too many attempts. So all entries with the same address,
password and country share one login:

- The first entry that starts logs in. Those that start with it wait and take its login. The last one to unload drops it.
- The login the setup dialog makes to check the password is taken by the entry it creates.
- A Prime robot needs a login that is valid for ten more minutes. Otherwise the account logs in again, once for all of them.
- An entry with an old password does not share, and is asked for the new one.

It is held in memory only, under a hash.

**Tried before:** a login per entry. After a restart, three robots logged in within a second. One account was locked, another
lost its rooms on all three robots. That the number of logins was the cause is **assumed**.

**Code:** `async_acquire` in [`cloud_account.py`](../../custom_components/roomba_plus/cloud_account.py).

## As few logins as possible

Each attempt on a locked account extends the lock, and Home Assistant tries a failed setup again every minute or so. So every
failure has its waiting time:

| Failure | What happens | Next login |
|---|---|---|
| any | whoever asks within 30 seconds gets the same answer | |
| cloud not reached, local robot | the robot runs on | after 10 minutes |
| password rejected, local robot | the robot runs on, Home Assistant asks for the password | after a day, or with the new password |
| account locked, local robot | the robot runs on, nobody is asked for a password | after an hour |
| cloud not reached, Prime robot | the setup is tried again by Home Assistant | with it |
| password rejected or account locked, Prime robot | Home Assistant stops and asks | with the answer |

For a locked Prime account, "try again later" would look right (`ConfigEntryNotReady`) and be wrong: that is eleven attempts in ten
minutes. The text for this case says first not to enter the password again.

**Code:** `FAILURE_REUSE_SECONDS` in [`cloud_account.py`](../../custom_components/roomba_plus/cloud_account.py), `_hold_logins` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py), `_prime_phase_connect` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### The reason is a text, not the library's words

Every error of roombapy-prime carries a `reason` from a fixed list. Each reason has a text in all languages: one for a failed setup,
and one for the login dialogs if a login can cause it. The error's own English text goes to the log only.

**Code:** `translation_key`, `flow_error`, `MQTT_REASONS` in [`cloud_errors.py`](../../custom_components/roomba_plus/cloud_errors.py).

### A local robot runs without its account

**Applies to:** Classic.

A rejected or unreachable account never stops a robot on the local network. It goes on with the rooms and maps stored last. When
none are stored, the entities for rooms cannot be made, and the entry is reloaded once when the cloud first answers.

**Seen on:** a restart without the cloud: a user was asked to name seven zones that the account had long named.

**Code:** `_phase_cloud`, `_reload_once_the_cloud_answers` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

## A new local password comes from the account

**Applies to:** Classic.

A robot gets a new password when it is reset or added to an account again. It then rejects the stored one for good. The
account names the current one in every login:

1. At setup a rejected password is replaced by the account's, and the connection is tried again. The new one is stored unless
   the robot rejects it too.
2. The login held anyway is asked first. It can be older than the reset. Then a new login is made, once an hour at most.
3. Without an account the entry says that the password was rejected, not that the robot cannot be reached.
4. While it runs, roombapy gives up after a rejection. The entry is set up again after a minute, which leads to step 1. The
   minute is for a robot that restarts and may reject for a moment.

**Code:** `async_password_from_account`, `async_watch` in [`local_password.py`](../../custom_components/roomba_plus/local_password.py), `_async_connect_client` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

## Never written down

Neither a password nor the address stands in the log or in a diagnostics download. The list of robots in a login holds their
passwords, so the log names its fields and never their values. The hash of the login stays out as well: with the address known, a
password can be guessed against it.

**Code:** `_log_login`, `async_diagnostics` in [`cloud_account.py`](../../custom_components/roomba_plus/cloud_account.py).

---

[Development](README.md) · [Home Assistant](home-assistant.md) · [Prime robots](prime-robots.md) · [Documentation home](../README.md)
