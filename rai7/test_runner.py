"""unittest discovery that fails closed when a selected project has no tests."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest


def main() -> int:
    directory = Path(sys.argv[1]).resolve(strict=True)
    # Project tests are explicitly trusted execution, unlike the passive doctor.
    sys.path.insert(0, str(directory.parent))
    suite = unittest.defaultTestLoader.discover(str(directory))
    if suite.countTestCases() == 0:
        print("Keine Python-Tests gefunden. Kein erfolgreicher Testlauf.", file=sys.stderr)
        return 2
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
