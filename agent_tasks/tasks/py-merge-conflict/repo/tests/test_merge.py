from src.merge import merge_latest


def test_sorted_merge():
    assert merge_latest([1, 3, 5], [2, 3, 4, 6]) == [1, 2, 3, 4, 5, 6]


def test_duplicate_keeps_right_value():
    assert merge_latest(["a", "b"], ["b", "c"]) == ["a", "b", "c"]


def test_one_side_empty():
    assert merge_latest([], [1, 2]) == [1, 2]
    assert merge_latest([1, 2], []) == [1, 2]
