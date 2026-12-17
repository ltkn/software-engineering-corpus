from matrix import expand


def test_cartesian_product():
    assert expand({"os": ["a", "b"], "node": [20, 22]}) == [
        {"os": "a", "node": 20},
        {"os": "a", "node": 22},
        {"os": "b", "node": 20},
        {"os": "b", "node": 22},
    ]


def test_include_merges_an_extra_key_or_adds_a_combination():
    out = expand({"os": ["a", "b"], "node": [20],
                  "include": [{"os": "b", "experimental": True}, {"os": "c", "node": 20}]})
    assert {"os": "b", "node": 20, "experimental": True} in out
    assert {"os": "c", "node": 20} in out
    assert {"os": "a", "node": 20} in out
    assert len(out) == 3


def test_exclude_removes_every_matching_key():
    out = expand({"os": ["a", "b"], "node": [20, 22],
                  "exclude": [{"os": "b", "node": 22}]})
    assert {"os": "b", "node": 22} not in out
    assert len(out) == 3
