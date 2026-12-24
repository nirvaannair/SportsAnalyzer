"""SportsAnalyzer's Python code."""

import os

from backend.core.settings import cfg

# By default numpy spreads every matrix calculation over all processor threads, and at the sizes used here they mostly wait
# for each other. It reads the number once, when it is first imported, so it is set here, before any other module.
os.environ.setdefault("OPENBLAS_NUM_THREADS", str(cfg("background.matrix_threads")))
