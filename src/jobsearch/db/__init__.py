"""Persistence layer (SQLite)."""

from jobsearch.db.repository import PostingRepository, SaveResult, connect

__all__ = ["PostingRepository", "SaveResult", "connect"]
