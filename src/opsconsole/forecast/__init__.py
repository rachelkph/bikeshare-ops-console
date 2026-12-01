"""30-minute run-out forecast: pure model, DuckDB build pipeline, server read path.

``model`` has no I/O (no DB, no filesystem) so both the DuckDB build
pipeline (Task 3) and the FastAPI server (Task 2) can import it.
"""
