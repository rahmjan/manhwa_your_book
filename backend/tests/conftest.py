import os
import tempfile

# Must run before any app module reads config.
os.environ["MANHWA_DATA"] = tempfile.mkdtemp(prefix="manhwa_test_")
