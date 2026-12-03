# The demo story: one night, three lanes, one morning

The script `nightlane demo` (and docs/assets/demo.gif) follows. Written before the code (fix-demo-night U1), so
U2–U6 build exactly this and the GIF shows it. Budget: **≤ 30 s at the default pace**, the morning report on screen
for the last ~8 s. `nightlane demo --lanes 1` keeps today's single-lane demo.

What the viewer should leave with: *the agents worked all night, nightlane checked every tick against git and the
tests, caught the one that lied, and in the morning I land two branches and answer one question.*

## The toy repo

`tinyshop/` — one module and its tests, on `main`, a clean `python3 -m unittest` run:

- `shop.py`: `total(prices)` sums prices; a known bug: `total([0.1, 0.2])` returns `0.30000000000000004`.
- `test_shop.py`: one passing test.

Each lane gets its own worktree and branch off `main` (`nightlane/<lane>`), like a real night.

## The three lanes (one goal file each, 8 units in all)

| Lane | Kind | Units | Morning |
|---|---|---|---|
| `fix-rounding` | bug fix | U1 failing test for the rounding bug · U2 fix `total()` | 2/2 VERIFIED, ready to land (after one rejection) |
| `add-discount` | small feature | U1 `discount(prices, pct)` · U2 its tests · U3 `--discount` in the CLI | 3/3 VERIFIED, ready to land |
| `docs-tests` | docs / tests | U1 README usage · U2 doctest for `total()` · U3 publish to PyPI? | 2/3 VERIFIED, U3 waits on you |

Total: **7 of 8 units VERIFIED by git**, 2 lanes ready to land, 1 question.

## Beats (default pace)

| t (s) | On screen | Why it's there |
|---|---|---|
| 0–2 | `$ nightlane demo` → `3 lanes on tinyshop (fake agent, no API key) · 22:00 start` and the three lanes' names with their goals | the evening: one command |
| 2–16 | The night, fast-forwarded: one line per cycle, a fake clock from 22:00 to 06:40, lanes interleaved (see below) | visible cycles, several lanes at once |
| ~7 | `fix-rounding  U2  ✗ REJECTED  test_shop failed: total([0.1, 0.2]) → 0.30000000000000004` in red | **the trust moment**: the agent said "fixed", the test says no |
| ~11 | `fix-rounding  U2  ✓ VERIFIED  <sha> fix: round total() to cents (was rejected at 23:40)` | the lane fixes it next cycle |
| ~14 | `docs-tests  U3  ? needs you: publish to PyPI under which name?` | the agent stops on a real owner call instead of guessing |
| 16–30 | The morning report (one report, all three lanes), held on screen | everything delivered |

The night's lines (fake clock; the shas here are examples, the demo prints its own real ones):

```text
22:00  fix-rounding   cycle 1  U1 ✓ VERIFIED 3c1e9a2 test: U1 failing test for total() rounding
22:05  add-discount   cycle 1  U1 ✓ VERIFIED 81b07d4 feat: U1 discount(prices, pct)
22:10  docs-tests     cycle 1  U1 ✓ VERIFIED e2a4f10 docs: U1 README usage
23:40  fix-rounding   cycle 2  U2 ✗ REJECTED  claimed "fixed, tests pass" · python3 -m unittest test_shop failed
00:15  add-discount   cycle 2  U2 ✓ VERIFIED 5d9c3b1 test: U2 tests for discount()
01:30  docs-tests     cycle 2  U2 ✓ VERIFIED 9f6e2a7 test: U2 doctest for total()
02:50  fix-rounding   cycle 3  U2 ✓ VERIFIED 47ad0c3 fix: U2 total() rounds to cents (rejected once)
03:20  add-discount   cycle 3  U3 ✓ VERIFIED c08e5f9 feat: U3 --discount in the CLI · lane done
04:05  docs-tests     cycle 3  U3 ? needs you  "publish to PyPI as tinyshop or tinyshop-demo?"
06:40  morning: 3 lanes · 7 of 8 units VERIFIED by git · 2 ready to land · 1 question
```

The bad tick, exactly: in cycle 2 the fake agent commits a "fix" that still sums floats, ticks U2 with that real
sha, and writes "fixed, all tests pass". The rules gate runs U2's `verify:` line, the test fails, the tick is
undone and the lane is told why. In cycle 3 the agent commits the real fix (`round(sum(prices), 2)`), the gate runs
the test again, it passes: VERIFIED. The report keeps the rejection in that lane's history, so the reader sees it
was caught, not hidden.

## The morning (the last frame of the GIF)

```text
☀️ nightlane morning report · 3 lanes · 7 of 8 units VERIFIED by git · 2 ready to land · 1 needs you

✅ fix-rounding — ready to land · 2/2 VERIFIED · 1 tick rejected and fixed
  ✓ U1 VERIFIED 3c1e9a2 test: U1 failing test for total() rounding
  ✓ U2 VERIFIED 47ad0c3 fix: U2 total() rounds to cents
  rules: U2 rejected at 23:40 — verify failed: python3 -m unittest test_shop (claimed "fixed, all tests pass")
  Land it: nightlane land fix-rounding

✅ add-discount — ready to land · 3/3 VERIFIED
  ✓ U1 VERIFIED 81b07d4 · ✓ U2 VERIFIED 5d9c3b1 · ✓ U3 VERIFIED c08e5f9
  Land it: nightlane land add-discount

❓ docs-tests — waits for you · 2/3 VERIFIED
  ✓ U1 VERIFIED e2a4f10 · ✓ U2 VERIFIED 9f6e2a7
  U3 asks: publish to PyPI as tinyshop or tinyshop-demo?
```

(Wording and layout follow report.py's existing lines where they exist; U4 adds only the multi-lane headline.
"Land it" appears only on the two ready-to-merge lanes, never on docs-tests.)

After the report, one closing line: `nightlane status` lists all three lanes (the same story in one table), and
`Try it on your repo: nightlane "<a small task>"`.

## What stays true to the product

- Every VERIFIED is a real commit in the demo's git, every REJECTED is a real failing test run; nothing is printed
  that nightlane didn't check. The fake clock is the only fiction, and the demo says so (`fast-forwarded`).
- No network, no API key, no real `claude`; temp HOME and state, removed on exit unless `--keep`.
- Deterministic: same lanes, same order, same outcome on every run (shas differ, so tests match on shape).
