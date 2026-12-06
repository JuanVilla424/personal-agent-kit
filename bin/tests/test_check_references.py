"""bin/check_references.py: a guide never points to a repo file that does not exist."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bin"))

import check_references  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "check_references.py"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "protocols").mkdir()
    (tmp_path / "protocols" / "memory-protocol.md").write_text("x")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "tool.py").write_text("x")
    (tmp_path / "AGENTS.md").write_text("Read protocols/memory-protocol.md first.\n")
    return tmp_path


def test_every_reference_exists(repo, capsys):
    assert check_references.main(["--root", str(repo)]) == 0
    assert "OK" in capsys.readouterr().out


def test_quiet_prints_nothing_on_success(repo, capsys):
    assert check_references.main(["--root", str(repo), "--quiet"]) == 0
    assert capsys.readouterr().out == ""


def test_a_dangling_reference_blocks(repo, capsys):
    (repo / "README.md").write_text("See protocols/gone.md and bin/tool.py.\n")
    assert check_references.main(["--root", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "README.md → 'protocols/gone.md' does not exist" in err
    assert "bin/tool.py" not in err


def test_prose_urls_placeholders_and_globs_are_ignored(repo):
    (repo / "AGENTS.md").write_text(
        "nothing/here.md https://x.io/a/b.md ~/x/y.md /etc/x/y.conf "
        "protocols/{name}.md protocols/*.md\n"
    )
    assert check_references.check(repo) == []


def test_a_missing_required_source_is_a_problem(repo):
    (repo / "AGENTS.md").unlink()
    assert check_references.check(repo) == ["the source itself is MISSING: AGENTS.md"]


def test_a_missing_optional_source_is_skipped(repo):
    assert not (repo / "ARCHITECTURE.md").exists()
    assert check_references.check(repo) == []


def test_opencode_instructions_and_mcp_commands_are_checked(repo):
    cfg = repo / "bin" / "opencode"
    cfg.mkdir()
    (cfg / "opencode.base.json").write_text(
        json.dumps(
            {
                "instructions": ["protocols/memory-protocol.md", "protocols/gone.md"],
                "mcp": {
                    "ok": {"command": ["python3", "bin/tool.py"]},
                    "bad": {"command": ["python3", "bin/missing.py", "--flag"]},
                },
            }
        )
    )
    assert check_references.check(repo) == [
        "bin/opencode/opencode.base.json → 'protocols/gone.md' does not exist",
        "bin/opencode/opencode.base.json → 'bin/missing.py' does not exist",
    ]


def test_a_file_inside_a_submodule_that_is_not_checked_out_is_not_dangling(repo):
    (repo / "helpers" / "ai18n").mkdir(parents=True)  # declared, never checked out
    (repo / ".gitmodules").write_text(
        '[submodule "helpers/ai18n"]\n\tpath = helpers/ai18n\n\turl = https://x.io/ai18n.git\n'
    )
    (repo / "AGENTS.md").write_text("Run helpers/ai18n/src/ai18n.py, never helpers/gone.py.\n")
    assert check_references.check(repo) == ["AGENTS.md → 'helpers/gone.py' does not exist"]


def test_the_real_repo_has_no_dangling_reference():
    assert check_references.check(SCRIPT.parents[1]) == []


def test_cli_exit_code(repo):
    (repo / "AGENTS.md").write_text("protocols/gone.md\n")
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(repo), "--quiet"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 1
    assert "commit blocked" in r.stderr
