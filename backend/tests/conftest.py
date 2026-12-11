import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Tests run offline: plain hybrid ranking, no reranker model download.
os.environ.setdefault("SEARCH_RANKER", "rrf")
os.environ.setdefault("ALLOWED_EMAIL_DOMAINS", "[]")  # tests sign up with @example.com addresses
