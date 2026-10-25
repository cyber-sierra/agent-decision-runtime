"""Split a result list into pages.

Pages are numbered from 1. An empty result list has exactly one page, which is
empty. Asking for a page number below 1 or above ``total_pages`` raises
ValueError, as does a page size below 1.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, List, Sequence, TypeVar

T = TypeVar("T")


@dataclass
class Page(Generic[T]):
    items: List[T]
    number: int
    total_pages: int
    has_next: bool
    has_previous: bool


def paginate(results: Sequence[T], page: int, page_size: int) -> Page[T]:
    if page_size < 1:
        raise ValueError("page_size must be at least 1")
    total_pages = max(1, len(results) // page_size)
    if page < 1 or page > total_pages:
        raise ValueError(f"page {page} out of range 1..{total_pages}")
    start = (page - 1) * page_size
    return Page(
        items=list(results[start : start + page_size]),
        number=page,
        total_pages=total_pages,
        has_next=page < total_pages,
        has_previous=page > 1,
    )
