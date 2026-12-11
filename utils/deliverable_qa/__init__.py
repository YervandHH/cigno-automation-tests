"""The deliverable collector behind scripts/collect_deliverable_results_and_notify.py, which builds the Daily QA Report.

One run:
  1. manifest   the cases a generation run started (deliverable-manifest-<env>.json, archived as it is read)
  2. revisit    each deliverable is opened in a logged-in browser, REVISIT_WORKERS sessions side by side (collect)
  3. checks     the DOM checks run on the page as it is visited; the claude-backed ones only capture their inputs
                (screenshot, section text) as ReviewJobs (checks, slide_rules)
  4. reviews    once every page has been visited, the ReviewJobs run on a thread pool (review_jobs, visual_review,
                plus utils.content_coherence and utils.client_facts)
  5. HTML       the report, the issue diff against the committed history, and the staged new history (report)

common        the check registry (CHECK_ORDER), the run's command-line options, the evidence directory, logging
screenshots   section and page screenshots saved as report evidence
"""
