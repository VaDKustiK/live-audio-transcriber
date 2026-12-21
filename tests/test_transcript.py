from live_transcriber.transcript import Line, TranscriptLogger, TranscriptModel


def make_model(qapp):
    return TranscriptModel()


def test_partial_then_final_merges_into_one_line(qapp):
    m = TranscriptModel()
    changed = []
    m.changed.connect(lambda: changed.append(1))
    finals = []
    m.finalized.connect(finals.append)

    m.on_partial("system", 1, "Hello")
    m.on_partial("system", 1, "Hello wor")
    m.on_partial("system", 1, "Hello world")
    assert len(m) == 1
    vis = m.visible(4)
    assert len(vis) == 1 and vis[0].text == "Hello world" and vis[0].final is False
    assert finals == []

    m.on_final("system", 1, "Hello world.")
    vis = m.visible(4)
    assert len(vis) == 1 and vis[0].text == "Hello world." and vis[0].final is True
    assert len(finals) == 1 and finals[0].text == "Hello world."
    assert len(changed) >= 4


def test_final_without_partial_and_empty_results(qapp):
    m = TranscriptModel()
    m.on_final("mic", 3, "Direct final line")
    assert [l.text for l in m.visible(4)] == ["Direct final line"]
    # empty final removes the live partial
    m.on_partial("mic", 4, "temporary")
    assert len(m.visible(4)) == 2
    m.on_final("mic", 4, "")
    assert [l.text for l in m.visible(4)] == ["Direct final line"]
    # empty partial without a line is ignored
    m.on_partial("mic", 5, "")
    assert [l.text for l in m.visible(4)] == ["Direct final line"]


def test_visible_keeps_partials_and_last_final_lines(qapp):
    m = TranscriptModel()
    for i in range(1, 7):
        m.on_final("system", i, f"line {i}")
    assert [l.text for l in m.visible(4)] == ["line 3", "line 4", "line 5", "line 6"]
    assert [l.text for l in m.visible(1)] == ["line 6"]
    m.on_partial("system", 7, "live")
    assert [l.text for l in m.visible(4)] == ["line 4", "line 5", "line 6", "live"]
    # two live partials (system + mic) both stay visible
    m.on_partial("mic", 1, "mine")
    assert [l.text for l in m.visible(4)] == ["line 5", "line 6", "live", "mine"]
    assert [l.text for l in m.visible(2)] == ["live", "mine"]


def test_two_sources_have_independent_lines(qapp):
    m = TranscriptModel()
    m.on_partial("system", 1, "System words")
    m.on_partial("mic", 1, "My words")
    assert len(m.visible(4)) == 2
    m.on_final("mic", 1, "My words.")
    vis = m.visible(4)
    # finalised lines are listed before live partials; both stay visible
    assert [(l.source, l.final) for l in vis] == [("mic", True), ("system", False)]


def test_discard_source_and_clear(qapp):
    m = TranscriptModel()
    m.on_final("system", 1, "keep me")
    m.on_partial("mic", 1, "drop me")
    m.discard_source("mic")
    assert [l.text for l in m.visible(4)] == ["keep me"]
    m.clear()
    assert m.visible(4) == []


def test_logger_writes_timestamped_lines(qapp, tmp_path):
    log = TranscriptLogger(enabled=True, directory=str(tmp_path), fmt="txt")
    assert log.enabled and log.path is not None and log.path.exists()
    log.log(Line("system", 1, "Hello there", True))
    log.log(Line("mic", 2, "Hi back", True), include_label=False)
    content = log.path.read_text(encoding="utf-8").splitlines()
    assert len(content) == 2
    assert "] [System] Hello there" in content[0] and content[0].startswith("[")
    assert content[1].endswith("Hi back") and "[You]" not in content[1]
    # timestamps look like [HH:MM:SS]
    assert content[0][1:3].isdigit() and content[0][3] == ":"


def test_logger_markdown_and_reconfigure(tmp_path):
    log = TranscriptLogger(enabled=False, directory=str(tmp_path), fmt="txt")
    log.log(Line("system", 1, "not logged", True))
    assert list(tmp_path.iterdir()) == []

    log.configure(True, str(tmp_path), "md")
    first = log.path
    assert first.suffix == ".md" and first.exists()
    log.log(Line("system", 1, "markdown line", True))
    assert "markdown line" in first.read_text(encoding="utf-8")
    assert first.read_text(encoding="utf-8").startswith("# Live transcript")

    # switching format opens a new session file
    log.configure(True, str(tmp_path), "txt")
    assert log.path != first and log.path.suffix == ".txt"

    log.configure(False)
    assert not log.enabled and log.path is None


def test_logger_bad_directory_does_not_raise(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    log = TranscriptLogger(enabled=True, directory=str(blocker / "sub"), fmt="txt")
    assert log.enabled is False
    assert log.last_error
    log.log(Line("system", 1, "ignored", True))  # must not raise
