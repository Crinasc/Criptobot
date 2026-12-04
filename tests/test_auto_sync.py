"""Testes da sincronização automática de histórico e saldo."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptobot_lab import auto_sync
from cryptobot_lab.database import Database, Settings


def _validated_settings() -> Settings:
    return Settings(
        binance_api_key="k" * 25,
        binance_api_secret="s" * 25,
        binance_connected=True,
        binance_last_checked_at="03/12/2026 10:00:00",
        binance_environment="demo",
        binance_testnet_api_key="tk" * 13,
        binance_testnet_api_secret="ts" * 13,
        binance_testnet_connected=True,
        binance_testnet_last_checked_at="03/12/2026 10:00:00",
    )


class FakeOverviewClient:
    def __init__(self, settings, timeout: int = 20):
        self.settings = settings
        self.timeout = timeout

    def get_account_overview(self):
        environment = self.settings.binance_environment
        total = 1500.0 if environment == "demo" else 0.0
        return {
            "success": True,
            "data": {
                "balances": {},
                "total_usdt": total,
                "available_usdt": total,
                "invested_usdt": 0.0,
            },
        }


class AutoSyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Database(Path(self.temporary.name) / "test.sqlite3")
        self.db.initialize()
        self.state = {}

    def test_validated_accounts_require_a_successful_check(self):
        self.assertEqual(auto_sync.validated_accounts(Settings()), [])
        partial = Settings(
            binance_api_key="k" * 25,
            binance_api_secret="s" * 25,
            binance_connected=True,
        )
        self.assertEqual(auto_sync.validated_accounts(partial), [])
        self.assertEqual(auto_sync.validated_accounts(_validated_settings()), ["demo", "testnet"])

    def test_ensure_auto_sync_runs_once_per_ttl(self):
        settings = _validated_settings()
        self.assertTrue(auto_sync.auto_sync_pending(settings, self.state))

        with patch.object(
            auto_sync,
            "sync_binance_history",
            return_value={"success": True, "imported": 2, "message": "2 importadas"},
        ) as sync_mock, patch.object(auto_sync, "BinanceClient", FakeOverviewClient):
            result = auto_sync.ensure_auto_sync(self.db, settings, self.state)

        self.assertEqual(sync_mock.call_count, 1)
        self.assertEqual(result["accounts"], ["demo", "testnet"])
        self.assertIn("demo", self.state[auto_sync.SNAPSHOTS_KEY])
        self.assertEqual(self.state[auto_sync.MESSAGE_KEY][0], "success")
        self.assertFalse(auto_sync.auto_sync_pending(settings, self.state))

        # Segunda execução dentro do TTL não consulta a Binance novamente.
        with patch.object(auto_sync, "sync_binance_history") as sync_mock2, patch.object(
            auto_sync, "BinanceClient", FakeOverviewClient
        ):
            auto_sync.ensure_auto_sync(self.db, settings, self.state)
        sync_mock2.assert_not_called()

    def test_preferred_snapshot_uses_active_when_it_has_funds(self):
        settings = _validated_settings()
        self.state[auto_sync.SNAPSHOTS_KEY] = {
            "demo": {"environment": "demo", "total_usdt": 1500.0},
            "testnet": {"environment": "testnet", "total_usdt": 20.0},
        }
        self.assertEqual(
            auto_sync.preferred_snapshot(settings, self.state)["environment"], "demo"
        )

        settings = Settings(binance_environment="testnet")
        self.assertEqual(
            auto_sync.preferred_snapshot(settings, self.state)["environment"], "testnet"
        )

    def test_preferred_snapshot_falls_back_to_account_with_funds(self):
        settings = Settings(binance_environment="testnet")
        self.state[auto_sync.SNAPSHOTS_KEY] = {
            "demo": {"environment": "demo", "total_usdt": 1500.0},
            "testnet": {"environment": "testnet", "total_usdt": 0.0},
        }
        self.assertEqual(
            auto_sync.preferred_snapshot(settings, self.state)["environment"], "demo"
        )

    def test_preferred_snapshot_reads_persisted_cache_without_session(self):
        auto_sync.save_sync_cache(
            self.db,
            {
                auto_sync.SNAPSHOTS_KEY: {
                    "demo": {"environment": "demo", "total_usdt": 10.0},
                    "testnet": {"environment": "testnet", "total_usdt": 80.0},
                }
            },
        )
        settings = Settings(binance_environment="testnet")
        snapshot = auto_sync.preferred_snapshot(settings, database=self.db)
        self.assertEqual(snapshot["environment"], "testnet")

    def test_start_auto_sync_does_not_call_the_api(self):
        auto_sync._workers.clear()
        with patch.object(auto_sync.threading, "Thread") as thread_cls:
            worker = thread_cls.return_value
            worker.is_alive.return_value = True
            auto_sync.start_auto_sync(self.db)
            auto_sync.start_auto_sync(self.db)
        thread_cls.assert_called_once()
        worker.start.assert_called_once()
        self.assertIn(auto_sync._database_key(self.db), auto_sync._workers)


if __name__ == "__main__":
    unittest.main()
