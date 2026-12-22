import datetime
import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from targetgate.npi import valid, synthetic, luhn_check_digit
from targetgate.pull import pull_fixture
from targetgate.analyze import build_lists, completeness
from targetgate.gate import check
from targetgate.pipeline import run, load_config

TODAY = datetime.date(2026, 8, 21)


def test_npi_checksum_roundtrip():
    for seed in (1, 42, 99999999):
        assert valid(synthetic(seed))
    good = synthetic(7)
    flipped = good[:9] + str((int(good[9]) + 1) % 10)
    assert not valid(flipped)


def test_synthetic_npis_are_non_issuable():
    assert all(r["npi"].startswith("9") and valid(r["npi"]) for r in pull_fixture())


def test_fixture_clears_gate():
    config = load_config()
    rows = pull_fixture()
    lists = build_lists(rows, config)
    assert check(rows, lists, TODAY.isoformat(), config, today=TODAY) == 0


def test_corrupted_fixture_refused():
    config = load_config()
    rows = pull_fixture("corrupted_nppes.jsonl")
    lists = build_lists(rows, config)
    assert check(rows, lists, TODAY.isoformat(), config, today=TODAY) == 1


def test_stale_snapshot_refused():
    config = load_config()
    rows = pull_fixture()
    lists = build_lists(rows, config)
    stale = (TODAY - datetime.timedelta(days=30)).isoformat()
    assert check(rows, lists, stale, config, today=TODAY) == 1


def test_ranking_prefers_complete_contacts():
    config = load_config()
    lists = build_lists(pull_fixture(), config)
    for m in lists:
        scores = [completeness(t) for t in m["targets"]]
        assert scores == sorted(scores, reverse=True)


def test_blocked_run_sends_nothing(tmp_path, monkeypatch):
    import targetgate.pipeline as pl
    outbox = pathlib.Path(pl.ROOT / "outbox")
    before = set(outbox.glob("*.md")) if outbox.exists() else set()
    assert run(source="corrupted", today=TODAY) == 1
    after = set(outbox.glob("*.md")) if outbox.exists() else set()
    assert after == before        # gate failure produced zero outbound files


def test_clean_run_delivers_to_outbox():
    import targetgate.pipeline as pl
    assert run(source="fixture", today=TODAY) == 0
    sales = pathlib.Path(pl.ROOT / "outbox" / f"{TODAY}-sales.md")
    assert sales.exists() and "| provider |" in sales.read_text()


def test_agent_loop_executes_real_tools():
    from targetgate.agent import run_agent, ScriptedModel, previous_rows
    rows = pull_fixture()
    brief, transcript = run_agent(ScriptedModel(), rows, previous_rows())
    tool_msgs = [t for t in transcript if t.get("role") == "tool"]
    assert len(tool_msgs) == 4                      # list_markets + 3 diffs
    assert "Network-change brief" in brief
    assert "Gus Formerly" in brief                  # dropped provider surfaced
    assert "new:" in brief                          # additions surfaced


def test_grounded_brief_passes_gate():
    from targetgate.agent import run_agent, grounding_gate, ScriptedModel, previous_rows
    rows = pull_fixture()
    brief, _ = run_agent(ScriptedModel(), rows, previous_rows())
    assert grounding_gate(brief, rows, previous_rows()) == 0


def test_hallucinated_npi_refused():
    from targetgate.agent import run_agent, grounding_gate, HallucinatingModel, previous_rows
    rows = pull_fixture()
    brief, _ = run_agent(HallucinatingModel(), rows, previous_rows())
    assert grounding_gate(brief, rows, previous_rows()) == 1


def test_timer_source_dry_run(monkeypatch, capsys):
    from targetgate import agent, emailer, pipeline, pull

    def unexpected(*args, **kwargs):
        raise AssertionError("dry run called a live adapter")

    monkeypatch.setenv("TARGETGATE_DRY_RUN", "true")
    monkeypatch.setenv("FOUNDRY_ENDPOINT", "unused")
    monkeypatch.setattr(pull, "pull_nppes", unexpected)
    monkeypatch.setattr(pipeline, "get_container", unexpected)
    monkeypatch.setattr(agent, "FoundryModel", unexpected)
    monkeypatch.setattr(emailer, "deliver", unexpected)
    assert run(source="nppes", today=TODAY) == 0
    output = capsys.readouterr().out
    assert "GATE: PASSED" in output
    assert "BRIEF GATE: PASSED" in output
    assert "DRY RUN: delivery skipped" in output

    assert run(source="corrupted", today=TODAY) == 1
    assert "GATE: FAILED" in capsys.readouterr().out


def test_invalid_dry_run_setting_stops_before_pull(monkeypatch):
    import pytest
    from targetgate import pull

    monkeypatch.setenv("TARGETGATE_DRY_RUN", "ture")
    monkeypatch.setattr(pull, "pull_nppes", lambda *args: pytest.fail("live pull"))
    with pytest.raises(ValueError, match="TARGETGATE_DRY_RUN"):
        run(source="nppes")
