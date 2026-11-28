"""The in-memory journal used by the loop tests satisfies the same contract as the SQL journal."""

import pytest

from journal_contract import CONTRACT
from loop_support import FakeJournal


@pytest.mark.parametrize("check", CONTRACT, ids=lambda f: f.__name__)
def test_fake_journal_honours_the_journal_contract(check) -> None:  # type: ignore[no-untyped-def]
    check(FakeJournal(), "tenant-a")
