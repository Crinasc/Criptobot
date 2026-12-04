import os
import unittest
from unittest.mock import patch

from cryptobot_lab.app_restart import (
    RESTART_EXIT_CODE,
    SUPERVISOR_ENV,
    request_restart,
)


class AppRestartTests(unittest.TestCase):
    def test_under_supervisor_exits_with_restart_code(self):
        with patch.dict(os.environ, {SUPERVISOR_ENV: "1"}):
            with patch("cryptobot_lab.app_restart.os._exit") as exit_mock:
                request_restart()

        exit_mock.assert_called_once_with(RESTART_EXIT_CODE)

    def test_without_supervisor_spawns_start_py_and_exits(self):
        with patch.dict(os.environ, {SUPERVISOR_ENV: ""}):
            with patch(
                "cryptobot_lab.app_restart.restart_application"
            ) as spawn_mock:
                with patch("cryptobot_lab.app_restart.os._exit") as exit_mock:
                    request_restart(delay=7)

        spawn_mock.assert_called_once_with(7)
        exit_mock.assert_called_once_with(0)


if __name__ == "__main__":
    unittest.main()
