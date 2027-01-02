import pytest

from tools import store_package_check


@pytest.mark.parametrize("github,runner", [("", ""), ("true", "self-hosted"), ("", "github-hosted")])
def test_the_store_package_is_installed_only_on_a_machine_that_github_discards(github, runner, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", github)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", runner)
    monkeypatch.setattr(store_package_check, "check", lambda *_, **__: pytest.fail("must not install anything"))
    with pytest.raises(SystemExit) as stopped:
        store_package_check.main(["--package", str(tmp_path / "a.msix"), "--model", "m", "--output", str(tmp_path)])
    assert stopped.value.code == 2
    assert "Wegwerfrechner" in capsys.readouterr().err
