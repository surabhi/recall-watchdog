"""Editing and loading the watchlist file: comments survive, no duplicates, clear errors."""

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from recallwatch import config, receipts, watchlist

EXAMPLE = Path(__file__).parents[1] / "config" / "watchlist.example.yaml"


@pytest.fixture
def wl_file(tmp_path, monkeypatch):
    path = tmp_path / "watchlist.yaml"
    monkeypatch.setattr(config, "WATCHLIST", path)
    return path


def test_append_keeps_comments_layout_and_indentation(wl_file):
    wl_file.write_text(EXAMPLE.read_text())
    msg = watchlist.append_item({"category": "toy", "brand": "LEGO", "product": "Duplo set"})
    text = wl_file.read_text()
    assert "Added" in msg
    assert "# Recalls in these categories" in text and "# 2-letter code in quotes" in text  # comments kept
    assert "  - category: toy\n    brand: LEGO\n" in text  # same indentation
    data = yaml.safe_load(text)
    assert data["items"][-1] == {"category": "toy", "brand": "LEGO", "product": "Duplo set"}
    assert len(data["items"]) == len(yaml.safe_load(EXAMPLE.read_text())["items"]) + 1


def test_append_to_empty_flow_list(wl_file):
    wl_file.write_text('# mine\nhousehold:\n  province: "ON"\nitems: []   # nothing yet\n')
    watchlist.append_item({"category": "food", "brand": "PC", "product": "cookies"})
    data = yaml.safe_load(wl_file.read_text())
    assert data["items"] == [{"category": "food", "brand": "PC", "product": "cookies"}]
    assert data["household"] == {"province": "ON"} and wl_file.read_text().startswith("# mine\n")


def test_append_refuses_when_items_is_not_last_and_shows_the_yaml(wl_file):
    original = '# mine\nitems: []\nhousehold:\n  province: "ON"\n'
    wl_file.write_text(original)
    with pytest.raises(SystemExit, match="add this under it by hand:\n- category: food"):
        watchlist.append_item({"category": "food", "brand": "PC", "product": "cookies"})
    assert wl_file.read_text() == original


def test_append_creates_the_file_and_skips_duplicates(wl_file):
    assert not wl_file.exists()
    watchlist.append_item({"category": "food", "brand": "PC", "product": "cookies"})
    msg = watchlist.append_item({"category": "food", "brand": "pc ", "product": "Cookies"})  # same item id
    assert msg.startswith("Already on the watchlist")
    assert len(yaml.safe_load(wl_file.read_text())["items"]) == 1


def test_promote_uses_append_and_does_not_duplicate(wl_file):
    receipts.ITEMS.write_text(
        json.dumps(
            [
                {
                    "category": "infant_product",
                    "brand": "Graco",
                    "product": "car seat",
                    "size": "",
                    "purchased": date.today().isoformat(),
                    "receipt_id": "a",
                }
            ]
        )
    )
    wl_file.write_text("# keep me\nitems:\n  - category: food\n    brand: PC\n    product: cookies\n")
    item_id = receipts.by_date()[0]["items"][0]["item_id"]
    assert "kept forever" in receipts.promote(item_id)
    assert "Already on the watchlist" in receipts.promote(item_id)
    text = wl_file.read_text()
    assert text.startswith("# keep me") and text.count("Graco") == 1


def test_add_interactive_reasks_instead_of_crashing(wl_file, monkeypatch, capsys):
    answers = iter(["spaceship", "vehicle", "Honda", "CR-V", "twenty", "1850", "2021"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    watchlist.add_interactive()
    out = capsys.readouterr().out
    assert "choose one of" in out and "4-digit year" in out
    assert yaml.safe_load(wl_file.read_text())["items"] == [
        {"category": "vehicle", "make": "Honda", "model": "CR-V", "year": 2021}
    ]


@pytest.mark.parametrize(
    "content, expected",
    [
        ("items: [", "isn't valid YAML"),
        ("items:\n  - category: spaceship\n    brand: X\n", "items.0.category"),
        ("household:\n  province: Ontari\n", "unknown province"),
        ("items:\n  - category: vehicle\n    make: Honda\n    model: CR-V\n", "need make, model and year"),
    ],
)
def test_load_or_exit_gives_one_clear_line(tmp_path, content, expected):
    path = tmp_path / "w.yaml"
    path.write_text(content)
    with pytest.raises(SystemExit) as exc:
        watchlist.load_or_exit(path)
    assert expected in str(exc.value) and str(path) in str(exc.value)


def test_watch_categories_are_free_text_normalized_and_deduped():
    from recallwatch.schemas import Watchlist

    wl = Watchlist.model_validate({"watch_categories": ["car_seats", " Toys ", "toys", "E-bikes"]})
    assert wl.watch_categories == ["car seats", "Toys", "E-bikes"]
    assert Watchlist.model_validate({"watch_categories": "toys"}).watch_categories == ["toys"]
    assert Watchlist.model_validate({"watch_categories": None}).watch_categories == []


@pytest.mark.parametrize(
    "content, expected",
    [
        ("watch_categories: [12]\n", "must be text"),
        ("watch_categories: [x]\n", "2-60 characters"),
        ("watch_categories: {a: 1}\n", "must be a list"),
        ("watch_categories: [" + ", ".join(f"c{n:02d}" for n in range(21)) + "]\n", "at most 20"),
    ],
)
def test_bad_watch_categories_fail_loudly(tmp_path, content, expected):
    # Review M9: a malformed value used to be silently ignored.
    path = tmp_path / "w.yaml"
    path.write_text(content)
    with pytest.raises(SystemExit) as exc:
        watchlist.load_or_exit(path)
    assert expected in str(exc.value)
