# Records the README GIF: `nightlane demo` (a night of three lanes) at its default pace, then the morning.
# Run from the repo root:   vhs docs/assets/demo.tape
# Needs vhs (brew install vhs). Writes docs/assets/demo.gif (about 2 min).
# The hidden setup installs this checkout into a throwaway venv and uses a
# temp HOME, so nothing personal (paths, config, notifier) reaches the GIF.
# It also drops the terminal/lane variables (as the demo does), so `nightlane status` lists every lane.
# 1200 px wide: GitHub shows the README about 880 px wide, wider recordings shrink the text below readable.
#
# Then shrink it under 5 MB (12 fps, 64 colours; ffmpeg comes with vhs):
#   ffmpeg -y -i docs/assets/demo.gif -filter_complex "[0:v]fps=12,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" /tmp/demo-small.gif && mv /tmp/demo-small.gif docs/assets/demo.gif
# The dashboard screenshot comes from the same demo run (headless Chrome; --virtual-time-budget lets the cards settle):
#   "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --hide-scrollbars \
#     --window-size=1280,900 --virtual-time-budget=8000 \
#     --screenshot="$PWD/docs/assets/dashboard.png" file:///tmp/nightlane-demo/dashboard/index.html
# Check every frame before publishing.

Output docs/assets/demo.gif

Require python3
Require git

Set Shell "bash"
Set FontSize 16
Set Width 1200
Set Height 900
Set Padding 16
Set Theme "Catppuccin Mocha"
Set TypingSpeed 40ms
Set Framerate 20
Set WindowBar Colorful

Hide
Type "unset CMUX_SURFACE_ID CMUX_WORKSPACE_ID TMUX TMUX_PANE HERDR_PANE_ID HERDR_ENV NIGHTLANE_LANE NIGHTLANE_BACKEND NIGHTLANE_HEADLESS" Enter
Type "export HOME=$(mktemp -d /tmp/ap-home.XXXX) NIGHTLANE_CONFIG=/dev/null NIGHTLANE_NO_NOTIFY=1 NIGHTLANE_STATE_DIR=/tmp/nightlane-demo/state PS1='$ '" Enter
Type "rm -rf /tmp/ap-vhs /tmp/nightlane-demo && python3 -m venv /tmp/ap-vhs && /tmp/ap-vhs/bin/pip install -q . && export PATH=/tmp/ap-vhs/bin:$PATH && clear" Enter
Sleep 25s
Show

Type "# Three agents, one night. nightlane checks every tick against git and the tests."
Sleep 1.2s
Enter
Type "nightlane demo --no-open --dir /tmp/nightlane-demo"
Sleep 600ms
Enter
Sleep 14s
Hide
Type "clear" Enter
Show
Type "# The morning:"
Sleep 600ms
Enter
Type "nightlane report | head -1"
Sleep 400ms
Enter
Sleep 2s
Type "nightlane status"
Sleep 400ms
Enter
Sleep 2s
Type "nightlane report --lane fix-rounding"
Sleep 400ms
Enter
Sleep 9s
