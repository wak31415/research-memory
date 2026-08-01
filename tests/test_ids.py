import time
from mem.ids import new_id

CROCKFORD = set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")


def test_new_id_is_26_char_crockford():
    i = new_id()
    assert len(i) == 26
    assert set(i) <= CROCKFORD


def test_new_ids_unique_and_time_ordered():
    a = new_id()
    time.sleep(0.002)
    b = new_id()
    assert a != b
    assert a < b  # ULIDs sort by creation time
