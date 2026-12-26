---
name: review-branch
description: Have an independent agent review the current branch, correct what it finds, and repeat until it finds nothing that has to be corrected. Use before a release, as the first step of the release skill, and when the owner asks for a review. Not after every feature.
---

# Review this branch until it is clean

The owner wants this **only before a release**, once for everything that is new since the last one. Do not start it
after building a feature: it takes long. Then the tests are enough. Changes that cannot break the program, such as
documents or a version number, need no review.

1. **Commit the work.** All tests pass. The review covers everything since the last tag: `git diff vX.Y.Z..HEAD`.
2. **Start the agent `reviewer`.** Name the commit. Tell it what the change should do, what it must not change, and
   what you are least sure about. Do not tell it that everything works.
3. **Check each finding yourself:** reproduce it before changing code. Reviewers are wrong sometimes.
4. **Correct the real ones** in group A, each with a test that fails without the correction. Small ones in group B too,
   if that is safe. Look for the same mistake in other places. Run all tests and commit.
5. **Again from step 2** with the same agent, but now only for the corrections and what they touch, so that it is
   quick. Corrections cause new bugs: the first one for 1.12.1 hid an outage again.
6. **It is clean** when a review of the last commit that changes the program finds nothing for group A. No correction
   goes out without a review, however small.
7. **Tell the owner** how many rounds and findings there were, what was corrected, and what you left alone and why.

After four rounds that still find something for group A, stop. The design is probably wrong: tell the owner what keeps
going wrong and suggest a simpler way. Never call a finding harmless to end the cycle.

- **Group A, before a release:** an error or cause that is hidden or invented in realistic logs, a crash or a hang,
  a broken rule from `CLAUDE.md`, or anything that worked in the last version.
- **Group B, can wait:** rare inputs, and weaknesses the last version had too. List them for the owner.
