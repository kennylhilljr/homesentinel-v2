import pytest

from homesentinel.ids import IdPrefix, is_id, new_id, new_ulid
from homesentinel.timeutil import ManualClock

SPEC_PREFIXES = {"dev", "grp", "alr", "act", "fnd", "sum", "spd", "mrg", "mrs", "sug"} | {
    "syn",
    "mig",
    "req",
}


def test_prefixes_are_those_of_the_spec() -> None:
    assert {prefix.value for prefix in IdPrefix} == SPEC_PREFIXES


@pytest.mark.parametrize("prefix", IdPrefix)
def test_new_id_has_its_prefix_and_a_ulid(prefix: IdPrefix) -> None:
    new = new_id(prefix)
    assert new.startswith(f"{prefix.value}_")
    assert len(new) == 4 + 26
    assert is_id(new, prefix)


def test_time_part_matches_the_ulid_specification_example() -> None:
    assert new_ulid(ManualClock(1469918176385))[:10] == "01ARYZ6S41"


def test_ids_sort_by_creation_time() -> None:
    clock = ManualClock(1_000)
    ids = []
    for _ in range(100):
        ids.append(new_id(IdPrefix.DEVICE, clock))
        clock.advance(1)
    assert ids == sorted(ids)


def test_ids_of_one_millisecond_differ() -> None:
    clock = ManualClock(1_000)
    assert len({new_ulid(clock) for _ in range(1_000)}) == 1_000


def test_time_limits() -> None:
    assert new_ulid(ManualClock(0)).startswith("0" * 10)
    assert new_ulid(ManualClock(2**48 - 1)).startswith("7ZZZZZZZZZ")
    for out_of_range in (-1, 2**48):
        with pytest.raises(ValueError, match="does not fit"):
            new_ulid(ManualClock(out_of_range))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "dev",
        "dev_",
        "grp_01ARYZ6S41TSV4RRFFQ69G5FAV",  # another prefix
        "dev_01ARYZ6S41TSV4RRFFQ69G5FA",  # too short
        "dev_01ARYZ6S41TSV4RRFFQ69G5FAVV",  # too long
        "dev_01ARYZ6S41TSV4RRFFQ69G5FAU",  # U is not in the alphabet
        "dev_81ARYZ6S41TSV4RRFFQ69G5FAV",  # more than 128 bits
        "dev_01ARYZ6S41TSV4RRFFQ69G5FAV\n",
    ],
)
def test_malformed_ids_are_refused(text: str) -> None:
    assert is_id("dev_01ARYZ6S41TSV4RRFFQ69G5FAV", IdPrefix.DEVICE)
    assert not is_id(text, IdPrefix.DEVICE)
