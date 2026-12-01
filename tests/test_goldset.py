from eval import check_goldset


def test_goldset_passes_all_checks():
    assert check_goldset.check(check_goldset.load_questions()) == []


def test_goldset_unchanged_since_lock():
    # No lock yet means the goldset is still in review; once locked, edits fail here.
    assert check_goldset.lock_problems() == []
