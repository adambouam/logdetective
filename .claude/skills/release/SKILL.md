---
name: release
description: Merge a finished branch into main, push it to GitHub, tag it and update the installed copy. Use only when the owner has asked for exactly that in this conversation, never on your own initiative.
argument-hint: "[version]"
---

# Release

Do only the steps the owner asked for. "Merge" does not mean "install".

1. **Look first.** `git status` is clean, `git fetch` shows nothing new on `main`, and the owner has tried the change
   or did not want to. The cycle in `review-branch` ended clean for the last commit that changes the program. If not,
   run it now. If it does not end clean, do not release, and tell the owner why.
2. **Documents.** Start the agent `doc-keeper` for everything since the last tag, now that the program no longer
   changes. Read its changes with `git diff`, check what you did not know, and commit them. It may run beside the tests.
3. **Version.** Patch for corrections, minor for new features. Change it in `logdetective/__init__.py` only. In
   `CHANGELOG.md`, put the version and today's date over what stands under "Next". A change that users cannot
   notice needs no version. Commit as "Set the version to X.Y.Z".
4. **Test everything** with the `test` skill, on Windows too. Stop if anything fails.
5. **Merge and push.** `git switch main && git merge --ff-only BRANCH`, then `git push origin main`. If it cannot be
   fast-forwarded, rebase the branch and test again. Never force a push.
6. **Tag** a new version: `git tag vX.Y.Z && git push origin vX.Y.Z`.
7. **Watch GitHub:** the push to `main` starts the tests there. `gh run list --branch main --limit 3`, then
   `gh run watch ID --exit-status`. Branches are not tested there unless someone starts it.
8. **Install** with `./install.sh`, but only if `pgrep -af "share/logdetective/logdetective.pyz"` finds nothing.
   Otherwise a window is open: do not close it. Ask the owner to leave it with `/exit`.
9. **Check** `logdetective --version` and `logdetective demo` in a temporary folder.
10. **Report** the version, what was tested and what was not. Copies on Windows and on servers have to be updated
    there. Offer to delete the merged branch; do not do it unasked.
