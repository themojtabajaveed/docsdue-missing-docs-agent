# Walkthrough storyboard (2 to 3 minutes)

A script for recording a short screen walkthrough of the sample-only demo. It is written for the local build (`make demo-public`, then open http://127.0.0.1:8080/demo). Every case named here is in the recorded sample dataset (`src/public/demo_snapshot/index.json`). Nothing in the demo is saved or sent, so you can rehearse as often as you like. **Reset demo** puts everything back.

Before recording: set the browser window to 1280 px wide, close other tabs, and press **Reset demo** once. If you record the deployed site instead, wake it first with `python scripts/warmup.py <url>`. A sleeping free host takes about a minute to answer.

| # | Time | Screen | What you do | What you say (suggested) |
|---|---|---|---|---|
| 1 | 0:00–0:15 | Review queue (`#/queue`) | Hold still on the banner, then point at the "Sample data" label. | "This is DocsDue, a prototype for small UK accountancy practices. Everything you'll see is made-up sample data. Nothing here is saved, and no email is ever sent." |
| 2 | 0:15–0:40 | Review queue | Move down the list with `J` and `K`. Stop on Merewood Design (DD-19). | "Each job is checked against its own checklist. The queue puts the jobs that need a person first. Here a bank statement may fill a gap, and the card shows what was requested beside what the document says, with the file it came from." |
| 3 | 0:40–1:10 | Evidence review (Saltmarsh Veterinary Practice, DD-06) | Open the job and press **Review evidence**. Point at Expected and Observed. | "The statement is dated a year before the quarter. The words on the right were read from the document and checked against its text. Rules make the decision, not the model. A person confirms it, with a reason, and that decision doesn't approve any email." |
| 4 | 1:10–1:45 | Chase draft (Ember & Oak Kitchens, DD-01) | Open the job's chase draft and press **Make a draft from the checklist**. Point at each line and its "From checklist item" note. | "The chase asks only for what is missing, in words built from the checklist. No document text is copied in. Every line says which checklist item it came from." |
| 5 | 1:45–2:10 | Chase draft: Checklist source card and Proof chain | Point at the Checklist source card and its own "Sample data" tag, then at the Proof chain. | "This card is the checklist the draft was built from, with its version. The proof chain shows Drafted, Approved, Opened in Gmail and Reported sent. Opening Gmail isn't proof of sending, and a report isn't a delivery receipt." |
| 6 | 2:10–2:35 | Chase draft | Press **Approve this exact message**. Show that Gmail stays a hand-off. | "Approval locks this exact message. In the real product a person then opens it in their own mailbox and presses Send themselves. DocsDue never sends." |
| 7 | 2:35–2:50 | Header | Press **Reset demo**. | "Reset puts everything back. It's a prototype on synthetic data. The README lists what the tests prove and what they don't." |

## Rules for the recording

- Use only the demo's sample data. Do not upload or show any real document, client name or email address. The demo's upload button refuses files anyway.
- Do not say the product is finished, certified or accurate on real documents. The tests don't show that (README, "What the tests do not prove").
- Don't quote accuracy percentages. If you mention the evaluation, say it was a single run on synthetic documents and point to `evals/`.
- Keep your own email address, browser bookmarks and notifications out of frame.
