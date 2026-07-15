from pocket_reader.text import split_sentences


def test_split_sentences():
    value = "Hello world. Next one!" + chr(10) + "Last"
    assert split_sentences(value) == ["Hello world.", "Next one!", "Last"]


def test_split_empty():
    assert split_sentences("  ") == []
