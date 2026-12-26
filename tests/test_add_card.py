from scripts import add_card


def test_a_card_already_in_the_pool_is_not_rewritten():
    path = add_card.POOL / "grizzly_bears.json"
    before = path.stat().st_mtime_ns

    assert add_card.main(["Grizzly Bears"]) == 0

    assert path.stat().st_mtime_ns == before
