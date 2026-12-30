"""`tests/clients.py`: the stand-ins refuse what the real clients refuse."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.clients import classic_client, cloud_client, prime_client, rest_client


def test_a_name_the_client_lacks_is_refused() -> None:
    """`robot.update_settings.assert_not_called()` passed for months: no
    client has an `update_settings`."""
    for client in (classic_client(), prime_client(), rest_client(), cloud_client()):
        with pytest.raises(AttributeError):
            client.update_settings.assert_not_called()
        with pytest.raises(AttributeError):
            client.update_settings = AsyncMock()


async def test_a_call_must_fit_the_real_method() -> None:
    robot = classic_client()
    await robot.send_command("start")
    robot.send_command.assert_awaited_once_with("start")
    with pytest.raises(TypeError):
        await robot.send_command()
    given = classic_client(send_command=AsyncMock(return_value=None))
    with pytest.raises(TypeError):
        await given.send_command("start", {}, "too many")


def test_a_coroutine_needs_an_async_mock() -> None:
    with pytest.raises(TypeError):
        classic_client(send_command=MagicMock())


async def test_a_shared_name_takes_either_signature() -> None:
    """The robot knows its own id, the REST client is given it."""
    both = prime_client()
    await both.get_robot_parts()
    await both.get_robot_parts("0123456789ABCDEF")
    with pytest.raises(TypeError):
        await rest_client().get_robot_parts()
    assert len(both.mock_calls) == 2
