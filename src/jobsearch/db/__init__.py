"""Persistence layer (SQLite)."""

from jobsearch.db.repository import PostingRepository, SaveResult, StoredMatch, connect

__all__ = ["PostingRepository", "SaveResult", "StoredMatch", "connect"]
