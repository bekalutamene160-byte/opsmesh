"""OPSMESH scripts — developer/operator CLI helpers.

Modules (all runnable as `python -m opsmesh.scripts.<name>`):
  seed              — create demo leads (+ optional completed runs) so the
                      dashboard has real data on first boot.
  db_reset          — safely delete the SQLite database file (explicit --yes).
  test_webhook_client — send a signed webhook to a running server (manual
                      smoke test; moved from the repo root where it was a
                      stray, uncollected file).
"""
