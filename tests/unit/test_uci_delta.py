from ezui.core.uci import values_equal


def test_values_equal_treats_lists_and_scalars():
    assert values_equal("1", "1")
    assert values_equal(["a", "b"], ["a", "b"])
    assert values_equal("a", ["a"])
    assert not values_equal("1", "2")
    assert values_equal(None, "")
