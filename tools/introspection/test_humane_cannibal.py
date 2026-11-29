import unittest
from pathlib import Path
from tools.introspection.humane_cannibal import verify_scout_registry, pre_graft_state_check

class TestHumaneCannibalGating(unittest.TestCase):
    def test_scout_registry_filter(self):
        # Should be True because file is not in registry's scope as a "scout"
        # Renamed to 'some_file.py' so it doesn't trigger the "scout" check
        self.assertTrue(verify_scout_registry(Path("tools/introspection/some_file.py")))

    def test_pre_graft_state_check(self):
        # Should be True because no memory file exists, so it proceeds
        self.assertTrue(pre_graft_state_check(Path("qwip"), Path("scout")))

if __name__ == '__main__':
    unittest.main()
