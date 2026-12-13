"""A tiny editable project to try the real Python test workflow."""
import unittest


class WorkspaceExample(unittest.TestCase):
    def test_edit_me(self):
        # Change the expected result to 5 to see a genuine failed run in rAi7.
        self.assertEqual(2 + 2, 4)


if __name__ == "__main__":
    unittest.main()
