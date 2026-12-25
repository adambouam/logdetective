---
name: review-branch
description: Have an independent agent review the current branch, then correct what it finds. Use when the owner asks for a review, or before merging a larger change.
---

# Review this branch

1. Commit the work, so that `git diff main...HEAD` shows all of it.
2. Start the agent `reviewer`. Tell it what the change should do, what it must not change, and what you are least
   sure about. Do not tell it that everything works.
3. Check each finding yourself: reproduce it before changing code. Reviewers are wrong sometimes.
4. Correct the real ones, each with a test that fails without the correction.
5. Run all tests. After large corrections, ask the same agent to look at those again.
6. Tell the owner how many findings there were, what was corrected, and what you left alone and why.
