import sys
import types
import unittest
from unittest.mock import Mock, patch

from process_lifecycle import terminate_process_tree


class ProcessTreeShutdownTests(unittest.TestCase):
    def test_stops_children_before_parent_and_waits_for_the_tree(self):
        child = Mock()
        root = Mock()
        root.children.return_value = [child]
        process = Mock()
        process.pid = 71
        process.poll.return_value = None
        fake_psutil = types.SimpleNamespace(
            Process=lambda pid: root,
            wait_procs=lambda items, timeout=None: (items, []),
            NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
            AccessDenied=type("AccessDenied", (Exception,), {}),
        )

        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            self.assertTrue(terminate_process_tree(process))

        child.terminate.assert_called_once_with()
        root.terminate.assert_called_once_with()
        process.wait.assert_called_once()
        child.kill.assert_not_called()
        root.kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
