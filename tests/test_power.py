import unittest
from unittest.mock import patch

from portbridge import power


class GuardTests(unittest.TestCase):
    def test_auto_starts_only_after_a_paired_connection(self):
        for link in ("busy", "retry", "offline", "unpaired", "dbi"):
            self.assertFalse(power.desired_power("auto", link, False, 0))
        self.assertTrue(power.desired_power("auto", "bridge", False, 999))

    def test_client_exit_or_launcher_handoff_does_not_release_guard(self):
        for link in ("bridge", "busy", "retry"):
            self.assertTrue(power.desired_power("auto", link, True, 999))
        for link in ("offline", "dbi", "unpaired"):
            self.assertTrue(power.desired_power("auto", link, True, power.ABSENCE_GRACE - 1))
            self.assertFalse(power.desired_power("auto", link, True, power.ABSENCE_GRACE))

    def test_explicit_hold_and_stop(self):
        self.assertTrue(power.desired_power("hold", "offline", False, 1000))
        self.assertFalse(power.desired_power("stop", "bridge", True, 0))

    def test_worker_does_not_depend_on_foreground_launcher(self):
        with patch.object(power, "_mode", side_effect=["auto", "stop", "stop"]), \
                patch.object(power, "KEY") as key, patch.object(power, "lock"), \
                patch.object(power, "mtp", return_value="bridge"), \
                patch.object(power, "state", return_value={"launcher": False, "sleep_rc": 0}), \
                patch.object(power, "prevent_pc_sleep") as inhibit, patch.object(power, "_publish") as publish:
            key.is_file.return_value = True
            power._worker()
            publish.assert_called_once_with("auto", True, "bridge", paired_seen=True, sleep_rc=0)
            inhibit.return_value.__enter__.assert_called_once()
            inhibit.return_value.__exit__.assert_called_once()
