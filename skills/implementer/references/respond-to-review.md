# Implementer: respond to the review

Triage each blocking finding before you fix anything. Write one line per finding: is it inside the issue's scope, can the supported setup reach it, and how severe is it. Judge severity by the reviewer's bar (the `reviewer` skill, step 4): who in the supported setup hits it, what they do to hit it, what they lose, and whether a careful senior developer would hold the merge for that.

The supported setup is what AGENTS.md, the README and the issue document, plus what the existing code already guarantees. Events the host itself produces count as reachable, however rare: a crash, power loss, a full disk, or the user interrupting the command. Another program changing the files the software reads or writes, while it runs, is outside the supported setup, unless AGENTS.md, the README or the issue says the project supports concurrent access. A change made by another user or a less trusted process, such as a race on a shared or world-writable folder, crosses a trust boundary, so it still counts as reachable. Check reachability against the docs and the code, and by trying the supported path where that's cheap.

Each line ends in one of four outcomes:

- **Fix it**: in scope, reachable or not ruled out, and it clears the bar, either by breaking a criterion or on its impact. An exception that's reachable or not ruled out always clears the bar. The exceptions are data loss, security holes, leaked credentials, and destructive or irreversible actions. Input that crosses a trust boundary, from users, the network or files from others, always counts as reachable.
- **Note it**: outside the supported setup, with the evidence that rules it out, marked with any exception that applies; or below the bar, with its impact.
- **Follow-up candidate**: real, but outside the issue's scope, so under "Only this issue" you don't fix it here. You file it as its own issue when you report (`report.md`).
- **Take it to the owner**: you disagree with it for another reason, or it questions the acceptance criteria themselves.

A finding that the change is "routed below its tier" isn't triaged: raise the tier (step 7 of `SKILL.md`), since only the owner lowers one.

A finding the reviewer labels "narrower variant of F<n>" and lists as non-blocking isn't triaged either, and you leave it unfixed: fixing it would spend another pass on a failure the last fix already narrowed. List it under Notes in your report (`report.md`), with the pass that found it, and don't stop for it before then. One the reviewer keeps blocking, with a supported path, is triaged like any other finding.

Fix what you marked to fix, and say how in your response. Other minor suggestions are optional. Then:

- **If the tier rose since the last pass**, whether you raised it or the owner did, push any fixes and take step 6 of `SKILL.md` again: wait for the checks, run the self-check on the fixes, and choose the reviewer for the new tier. Then dispatch the next pass as "After a raise" in step 7 of `SKILL.md` says.
- **Otherwise, if you fixed anything**, push the fixes and take step 6 of `SKILL.md` again: wait for the checks, run the self-check on the fixes, and choose the reviewer. Then dispatch a re-review with the same template and command, in a new worker named for its pass, such as `--name review-pr-<N>-pass2 --display-name "Reviewer: PR #<N> pass 2"`. Fill in Previous candidate and Changed outside Git, and fill in Review history so the new reviewer has the earlier findings, your triage of each one with its evidence, each fix's regression example, and the pass count. The re-reviewer settles your triage of each finding you didn't fix. Don't send the re-review to the earlier worker, which would reuse its session.
- **If you fixed nothing**, because you triaged every blocking finding away, don't dispatch a re-review. Take the triage, with its evidence, to the owner.

Don't argue a point back and forth with the reviewer. If you disagree with a blocking finding for a reason other than scope, reachability or the bar, a re-reviewer keeps one you triaged, or a finding questions the acceptance criteria themselves, stop and take it to the owner with your evidence; the owner settles it.
