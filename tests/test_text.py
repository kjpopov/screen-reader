from screen_reader.text import indexed_sentences, split_sentences


def test_split_sentences():
    value = "Hello world. Next one!" + chr(10) + "Last"
    assert split_sentences(value) == ["Hello world.", "Next one!", "Last"]


def test_split_empty():
    assert split_sentences("  ") == []


def test_long_word_preserves_indexes_across_sentences():
    assert list(indexed_sentences("Go. abcdefghijkl x. End.", max_chars=5)) == [
        (0, "Go."), (1, "abcde"), (1, "fghij"), (1, "kl x."), (3, "End."),
    ]
