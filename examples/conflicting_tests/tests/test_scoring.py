from scoring import bonus


def test_bonus_doubles():
    assert bonus(5) == 10


def test_bonus_for_five_is_fifteen():
    # contradicts the test above: no correct implementation can satisfy both
    assert bonus(5) == 15
