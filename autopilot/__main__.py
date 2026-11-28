"""`python -m autopilot …` = the `autopilot` console script."""
import sys

from autopilot.cli import main

if __name__ == '__main__':
    sys.exit(main())
