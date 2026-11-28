# Records the README GIF: `nightlane demo` at its default pace.
# Run from the repo root:   vhs docs/launch/demo.tape
# Needs vhs (brew install vhs). Writes docs/assets/demo.gif.
# The hidden setup installs this checkout into a throwaway venv and uses a
# temp HOME, so nothing personal (paths, config, notifier) reaches the GIF.

Output docs/assets/demo.gif

Require python3
Require git

Set Shell "bash"
Set FontSize 14
Set Width 1400
Set Height 760
Set Padding 18
Set Theme "Catppuccin Mocha"
Set TypingSpeed 45ms
Set WindowBar Colorful

Hide
Type "export HOME=$(mktemp -d /tmp/ap-home.XXXX) NIGHTLANE_CONFIG=/dev/null NIGHTLANE_NO_NOTIFY=1 PS1='$ '" Enter
Type "rm -rf /tmp/ap-vhs /tmp/nightlane-demo && python3 -m venv /tmp/ap-vhs && /tmp/ap-vhs/bin/pip install -q . && export PATH=/tmp/ap-vhs/bin:$PATH && clear" Enter
Sleep 25s
Show

Type "# Run coding agents overnight. Wake up to commits, not claims."
Sleep 1.2s
Enter
Type "nightlane demo --no-open --dir /tmp/nightlane-demo"
Sleep 600ms
Enter
Sleep 15s
Sleep 6s
Type "nightlane verify /tmp/nightlane-demo/repo/NIGHTLANE-demo.md; echo exit=$?"
Sleep 500ms
Enter
Sleep 6s
