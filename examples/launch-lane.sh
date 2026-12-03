# Hand-written lane launcher. `nightlane run <goal.md> --backend cmux` does the same without editing a file.
# Lane launcher — open in a NEW cmux tab:
#   cmux new-workspace --name "lane X" --cwd <project> --command "zsh <this file>" --focus false
# Edit PROJECT and GOAL, then copy per lane.
PROJECT=/path/to/project
GOAL=$PROJECT/.claude/plans/active/NIGHTLANE-x.md
cd "$PROJECT"
# built-in 429/529 backoff that can wait for the limit reset (research §12); hook-stopfail records the reset too
export CLAUDE_CODE_RETRY_WATCHDOG=1
exec claude --permission-mode bypassPermissions "Run this command: \`python3 ~/nightlane/hooks/nightlane.py start $GOAL --until 08:00\`, then read that goal file and do cycle 1: ONE unit (the first unticked one), write the progress file, and end the reply with NIGHTLANE: CONTINUE."
