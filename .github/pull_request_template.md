## What changed

<!-- One change per PR. -->

## Why

## Proof

<!-- What you ran and what it printed. VERIFIED beats CLAIMED. -->

- [ ] `python3 -m unittest discover -s tests -p 'test_*.py'` passes
- [ ] New behaviour has a test that fails without the change
- [ ] Tests don't depend on the wall clock or on test order
- [ ] Hooks still exit 0 on every path; backend calls are failure-tolerant
- [ ] Stdlib only in the core path; no private data in docs or fixtures
