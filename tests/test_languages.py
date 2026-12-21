import pytest

from live_transcriber.languages import (
    LanguageFilter,
    filter_text,
    language_script,
    normalize_active,
    script_of,
)


@pytest.fixture(scope="module")
def lf():
    f = LanguageFilter()
    f.warm_up()
    return f


def test_script_of():
    assert script_of("Hello") == "latin"
    assert script_of("Привет") == "cyrillic"
    assert script_of("Γεια") == "greek"
    assert script_of("12345 !!!") is None
    assert language_script("ru") == "cyrillic"
    assert language_script("en") == "latin"
    assert language_script("el") == "greek"


def test_normalize_active():
    assert normalize_active(["DE", "xx", "en", "de"]) == ["de", "en"]
    assert normalize_active([]) == ["en"]
    assert normalize_active(["zzz"]) == ["en"]


def test_english_only_drops_german_and_russian(lf):
    assert lf.filter_text("I think we should ship it tomorrow.", ["en"]) == "I think we should ship it tomorrow."
    assert lf.filter_text("Ich habe das gemacht.", ["en"]) == ""
    assert lf.filter_text("Привет, как дела?", ["en"]) == ""


def test_german_active_keeps_german(lf):
    assert lf.filter_text("Ich habe das gemacht.", ["de"]) == "Ich habe das gemacht."
    assert lf.filter_text("I think we should ship it tomorrow.", ["de"]) == ""


def test_russian_and_ukrainian_use_cyrillic_script(lf):
    assert lf.filter_text("Привет, как дела?", ["ru"]) == "Привет, как дела?"
    assert lf.filter_text("Привет, как дела?", ["en"]) == ""
    assert lf.filter_text("Привіт, як справи? Дякую.", ["uk"]) == "Привіт, як справи? Дякую."
    assert lf.filter_text("Привіт, як справи? Дякую.", ["ru"]) == ""
    assert lf.filter_text("Привет, как дела? Спасибо.", ["uk"]) == ""
    assert lf.filter_text("Привет, как дела? Спасибо.", ["ru", "uk"]) == "Привет, как дела? Спасибо."


def test_greek(lf):
    assert lf.filter_text("Καλημέρα σε όλους.", ["en", "el"]) == "Καλημέρα σε όλους."
    assert lf.filter_text("Καλημέρα σε όλους.", ["en"]) == ""


def test_code_switching_keeps_checked_languages(lf):
    # German + English + Russian in one sentence, all three active -> nothing dropped
    text = "Okay, das Meeting startet jetzt, and we should check the Deadline, да?"
    out = lf.filter_text(text, ["en", "de", "ru"])
    assert out == text
    # English + Russian active, German off: German words are removed, the rest stays
    mixed = "Да, это нормально, let's do it."
    assert lf.filter_text(mixed, ["en", "ru"]) == mixed
    assert lf.filter_text(mixed, ["en"]) == "let's do it."
    # English only: German words inside an English sentence are dropped
    out = lf.filter_text("So, now we need to die Deadline besprechen.", ["en"])
    assert out.startswith("So, now we need to")
    assert "besprechen" not in out


def test_english_with_german_enabled_keeps_everything(lf):
    for text in (
        "Das ist wirklich gut, I think we should do it.",
        "Guten Morgen, wie geht es dir?",
        "Thank you very much.",
        "This is a test of the emergency broadcast system.",
        "So, now we need to die Deadline besprechen.",
    ):
        assert lf.filter_text(text, ["en", "de"]) == text


def test_french_spanish_filtering(lf):
    assert lf.filter_text("Bonjour tout le monde, comment ça va?", ["en", "fr"]) == "Bonjour tout le monde, comment ça va?"
    assert lf.filter_text("Bonjour tout le monde, comment ça va?", ["en"]) == ""
    es = "Hola, ¿cómo estás? Muy bien, gracias."
    assert lf.filter_text(es, ["en", "es"]) == es
    assert lf.filter_text(es, ["en"]) == ""


def test_off_mode_and_empty_input(lf):
    assert lf.filter_text("Ich habe das gemacht.", ["en"], "off") == "Ich habe das gemacht."
    assert lf.filter_text("", ["en"]) == ""
    assert lf.filter_text("   ", ["en"]) == "   "
    assert lf.filter_text("123 456", ["en"]) == "123 456"
    assert lf.filter_text("...", ["en"]) == "..."


def test_lenient_keeps_uncertain_words(lf):
    strict = lf.filter_text("Guten Morgen, wie geht es dir?", ["en", "de"], "strict")
    assert strict == "Guten Morgen, wie geht es dir?"
    # an English sentence with a rare proper noun is not lost in strict mode either
    assert lf.filter_text("Kubernetes is great.", ["en"]) == "Kubernetes is great."


def test_punctuation_cleanup_after_dropped_words(lf):
    out = lf.filter_text("Hello , Ich habe das gemacht , world !", ["en"])
    assert "  " not in out
    assert ", ," not in out
    assert out.endswith("!")


def test_shared_filter_singleton():
    assert filter_text("Hello there", ["en"]) == "Hello there"
