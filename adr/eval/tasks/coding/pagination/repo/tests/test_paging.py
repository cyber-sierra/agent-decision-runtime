from app.paging import paginate


def test_two_full_pages():
    results = list(range(10))
    first = paginate(results, 1, 5)
    assert first.items == [0, 1, 2, 3, 4]
    assert first.has_next
    second = paginate(results, 2, 5)
    assert second.items == [5, 6, 7, 8, 9]
    assert not second.has_next
