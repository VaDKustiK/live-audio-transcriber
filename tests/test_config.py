from live_transcriber.config import (
    DEFAULT_STYLE_QSS,
    SPECS,
    SUPPORTED_LANGUAGES,
    Config,
    generate_template,
    normalize_all,
    parse_kv,
    update_text,
)


def test_parse_kv_basics():
    text = """
    # comment
    font-size = 24
    background-color = rgba(15, 15, 18, 0.82)
    font-family = "Inter"
    weird-key = value   # trailing comment
    novalue
    """
    kv = parse_kv(text)
    assert kv["font-size"] == "24"
    assert kv["background-color"] == "rgba(15, 15, 18, 0.82)"
    assert kv["font-family"] == "Inter"
    assert kv["weird-key"] == "value"
    assert "novalue" not in kv


def test_template_roundtrip_gives_defaults():
    template = generate_template(normalize_all({}))
    kv = parse_kv(template)
    assert set(kv) == {s.key for s in SPECS}
    assert normalize_all(kv) == normalize_all({})
    assert "active-languages = en" in template
    assert "compute-mode = cpu" in template
    assert "mic-enabled = false" in template
    # the prompt's example keys are all present
    for key in ("font-family", "font-size", "background-enabled", "background-color", "text-color",
                "border-radius", "padding", "max-width-percent", "max-lines", "compute-mode",
                "mic-enabled", "mic-device", "active-languages", "save-transcript"):
        assert key in kv


def test_update_text_preserves_comments_and_unknown_keys():
    text = "# my header\nfont-size = 20  # keep me\ncustom-key = 1\n"
    out = update_text(text, {"font-size": "28", "max-lines": "5"})
    assert "# my header" in out
    assert "custom-key = 1" in out
    assert "font-size = 28" in out
    assert "max-lines = 5" in out
    kv = parse_kv(out)
    assert kv["font-size"] == "28" and kv["max-lines"] == "5"


def test_normalize_value_validation():
    v = normalize_all({
        "font-size": "999",
        "max-lines": "0",
        "background-enabled": "yes",
        "background-color": "not-a-colour",
        "text-color": "#abc",
        "active-languages": "de,xx,ru,de",
        "compute-mode": "quantum",
        "language-filter": "STRICT",
        "save-transcript": "off",
        "vad-threshold": "5",
        "transcript-format": "docx",
    })
    assert v["font-size"] == "96"
    assert v["max-lines"] == "1"
    assert v["background-enabled"] == "true"
    assert v["background-color"] == "rgba(15, 15, 18, 0.82)"
    assert v["text-color"] == "#abc"
    assert v["active-languages"] == "de,ru"
    assert v["compute-mode"] == "cpu"
    assert v["language-filter"] == "strict"
    assert v["save-transcript"] == "false"
    assert v["vad-threshold"] == "0.95"
    assert v["transcript-format"] == "txt"


def test_active_languages_never_empty():
    v = normalize_all({"active-languages": "xx,yy"})
    assert v["active-languages"] == "en"
    cfg = Config()
    cfg.values = v
    assert cfg.active_languages == ["en"]


def test_config_load_creates_files_and_save_roundtrip(tmp_path):
    cfg = Config(tmp_path / "confdir")
    cfg.load()
    assert cfg.path.is_file() and cfg.qss_path.is_file()
    assert cfg.qss_path.read_text(encoding="utf-8") == DEFAULT_STYLE_QSS
    assert cfg.get_int("font-size") == 20
    assert cfg.get_bool("mic-enabled") is False
    assert cfg.active_languages == ["en"]

    # add a user comment and an unknown key, then save a change
    text = cfg.path.read_text(encoding="utf-8").replace("# --- Appearance ---", "# --- Appearance ---\n# my note")
    text += "my-own-key = 42\n"
    cfg.path.write_text(text, encoding="utf-8")
    cfg.load()
    assert cfg.save({"font-size": 31, "mic-enabled": True, "active-languages": ["en", "de", "ru"]}) is True
    on_disk = cfg.path.read_text(encoding="utf-8")
    assert "# my note" in on_disk and "my-own-key = 42" in on_disk

    cfg2 = Config(tmp_path / "confdir")
    cfg2.load()
    assert cfg2.get_int("font-size") == 31
    assert cfg2.get_bool("mic-enabled") is True
    assert cfg2.active_languages == ["en", "de", "ru"]
    assert cfg2.save({"font-size": 31}) is False  # nothing changed


def test_overlay_qss_combines_config_and_user_style(tmp_config):
    tmp_config.qss_path.write_text("#subtitleCard { border: 2px solid red; }\n", encoding="utf-8")
    qss = tmp_config.overlay_qss()
    assert "#subtitleCard" in qss
    assert "border: 2px solid red" in qss
    assert qss.index("#subtitleCard") < qss.index("border: 2px solid red")
    assert "rgba(15, 15, 18, 0.82)" in qss


def test_every_supported_language_is_listed():
    assert len(SUPPORTED_LANGUAGES) == 25
    for code in ("en", "de", "ru", "fr", "es", "uk", "el", "mt", "sl"):
        assert code in SUPPORTED_LANGUAGES
