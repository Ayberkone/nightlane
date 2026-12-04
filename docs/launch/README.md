# Launch kit (drafts, nothing posted)

Everything here is a draft for the owner. Nothing in this folder has been posted, submitted or published. The repo is `Ayberkone/nightlane` and the PyPI package is `nightlane`.

| File | What it is |
|---|---|
| [`facts.md`](facts.md) | Today's numbers and features, dated, with how each was made. Every number in a post must be here (`tests/test_launch_copy_u1.py`) |
| [`demo-story.md`](demo-story.md) | The script `nightlane demo` and the GIF follow: one night, three lanes, one morning |
| [`demo.tape`](demo.tape) | [VHS](https://github.com/charmbracelet/vhs) tape that records `docs/assets/demo.gif` (the README GIF) |
| [`show-hn.md`](show-hn.md) | Show HN title + post |
| [`reddit-claudeai.md`](reddit-claudeai.md) | r/ClaudeAI post |
| [`x-thread.md`](x-thread.md) | X / Bluesky thread |
| [`awesome-herdr.md`](awesome-herdr.md) | The awesome-herdr list row, where it goes, and the list's own submit checklist |
| [`linkedin.md`](linkedin.md) | LinkedIn post, English and Turkish |
| [`launch-check.md`](launch-check.md) | Every claim in the posts checked against the 3.1.0 a stranger installs from PyPI: commands, links, numbers, and the posting checklist |
| [`blog-nights.md`](blog-nights.md) | Blog post "N nights of unattended agents: what broke", aggregate numbers only |
| [`night_stats.py`](night_stats.py) | Prints those numbers from a **temp copy** of a state dir (`--state-dir DIR [--json]`), counts only, no names or paths. Re-run it before posting |

## Re-recording the assets

From the repo root, with `vhs` (`brew install vhs`) and Google Chrome installed:

```sh
vhs docs/launch/demo.tape        # ~2 min: installs this checkout into /tmp/ap-vhs, runs the three-lane night, then the morning (report, status), writes docs/assets/demo.gif
# then shrink it under 5 MB (12 fps, 64 colours; ffmpeg comes with vhs):
ffmpeg -y -i docs/assets/demo.gif -filter_complex "[0:v]fps=12,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" /tmp/demo-small.gif && mv /tmp/demo-small.gif docs/assets/demo.gif
# dashboard screenshot from the same demo run (no private paths: the demo uses its own temp state)
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new --hide-scrollbars \
  --window-size=1280,900 --virtual-time-budget=8000 \
  --screenshot="$PWD/docs/assets/dashboard.png" file:///tmp/nightlane-demo/dashboard/index.html
```

The tape uses a temp `HOME`, `NIGHTLANE_CONFIG=/dev/null` and `NIGHTLANE_NO_NOTIFY=1`, and the demo runs in `/tmp/nightlane-demo`, so no personal path, config or notifier shows up. `--virtual-time-budget` lets the dashboard's card animation settle before the shot. Check every frame before publishing anyway.

## Before posting (owner checklist)

- [x] The repo has the `herdr-plugin` GitHub topic, so herdr.dev/plugins lists `integrations/herdr/`.
- [x] Repo is public, the name is final, `OWNER` is replaced everywhere (`grep -rn OWNER README.md docs plugins integrations`).
- [ ] The GIF matches the current demo output (re-record after any change to `nightlane demo` or the report).
- [ ] `pipx install nightlane` works from a clean machine (the README path).
- [ ] Post at a time you can answer comments for 2–3 hours. Answer the "why not a while-loop?" question with the README table.
- [ ] Be clear in every post that it's a personal project and Claude Code first.
