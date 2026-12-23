"""Entry point used by the .bat files and the Windows task: python run_smith.py <command> --home <folder>."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from smith.cli import main  # noqa: E402

sys.exit(main())
