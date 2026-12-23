"""Smith's self-tests. They never ask the real PC or the internet (2.0.0: SMITH_NO_HOST)."""
import os

os.environ["SMITH_NO_HOST"] = "1"
