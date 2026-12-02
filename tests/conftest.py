import pytest


@pytest.fixture(autouse=True)
def neutral_git_config(tmp_path_factory, monkeypatch):
    """Tests make git commits; don't let the developer's global git config (commit signing,
    hooks, default branch, ...) change the outcome. Tests that need a specific global config
    set GIT_CONFIG_GLOBAL themselves."""
    cfg = tmp_path_factory.mktemp("gitcfg") / "gitconfig"
    cfg.write_text("[user]\n\tname = Test\n\temail = test@example.com\n[commit]\n\tgpgsign = false\n"
                   "[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
