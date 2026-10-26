"""Hidden oracle: walking every page returns every result exactly once, and the
documented edge cases hold."""

import pytest

from app.paging import paginate


@pytest.mark.parametrize("count", [0, 1, 4, 5, 6, 11, 99, 100, 101])
@pytest.mark.parametrize("size", [1, 5, 10, 100])
def test_walking_pages_returns_everything(count, size):
    results = list(range(count))
    first = paginate(results, 1, size)
    seen = []
    for number in range(1, first.total_pages + 1):
        page = paginate(results, number, size)
        assert page.number == number
        assert page.total_pages == first.total_pages
        assert page.has_previous == (number > 1)
        assert page.has_next == (number < first.total_pages)
        seen.extend(page.items)
    assert seen == results
    expected_pages = max(1, -(-count // size))
    assert first.total_pages == expected_pages


def test_empty_results_have_one_empty_page():
    page = paginate([], 1, 10)
    assert page.items == [] and page.total_pages == 1 and not page.has_next


@pytest.mark.parametrize("bad_page", [0, -1, 4])
def test_out_of_range_page_raises(bad_page):
    with pytest.raises(ValueError):
        paginate(list(range(21)), bad_page, 10)


def test_bad_page_size_raises():
    with pytest.raises(ValueError):
        paginate([1, 2], 1, 0)
