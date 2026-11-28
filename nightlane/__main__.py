"""`python -m nightlane …` = the `nightlane` console script."""
import sys

from nightlane.cli import main

if __name__ == '__main__':
    sys.exit(main())
