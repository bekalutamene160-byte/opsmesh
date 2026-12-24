"""Root conftest — guarantees `import opsmesh` works no matter how pytest is
invoked (``pytest``, ``python -m pytest``, IDE runners, absolute paths).

The 2.1 upgrade package shipped a Test script that ran pytest from the
package folder instead of the project root, so the ``opsmesh`` package was
not importable and collection failed with::

    ModuleNotFoundError: No module named 'opsmesh'

This conftest sits at the repository root, so pytest loads it before any
test module and inserts the repo root at the front of ``sys.path``.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
