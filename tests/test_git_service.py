"""Unit tests for GitHub URL validation, sanitization, and hardened git cloning."""

import pytest
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.config import settings
from app.core.exceptions import RepoSecurityError
from app.core.git_service import validate_github_url, clone_repository, get_dir_size_mb


@pytest.mark.parametrize(
    "valid_url,expected_owner,expected_repo,expected_id",
    [
        ("https://github.com/octocat/Hello-World", "octocat", "Hello-World", "octocat_Hello-World"),
        ("https://github.com/pallets/flask.git", "pallets", "flask", "pallets_flask"),
        ("https://github.com/psf/requests", "psf", "requests", "psf_requests"),
        ("https://github.com/fastapi/fastapi", "fastapi", "fastapi", "fastapi_fastapi"),
    ],
)
def test_validate_github_url_valid(valid_url, expected_owner, expected_repo, expected_id):
    """Verify valid GitHub HTTPS URLs parse correctly."""
    owner, repo, repo_id = validate_github_url(valid_url)
    assert owner == expected_owner
    assert repo == expected_repo
    assert repo_id == expected_id


@pytest.mark.parametrize(
    "malicious_or_invalid_url",
    [
        "http://github.com/insecure/repo",  # Insecure HTTP
        "https://gitlab.com/user/project",   # Non-GitHub host
        "https://bitbucket.org/user/repo",   # Non-GitHub host
        "git@github.com:owner/repo.git",    # SSH syntax
        "file:///etc/passwd",               # Local file URL
        "https://github.com/../../etc",      # Traversal
        "https://github.com/owner/..",       # Traversal
        "https://github.com/owner/repo; rm -rf /",  # Command injection
        "https://github.com/owner/repo$(whoami)",   # Command substitution
        "https://github.com/owner/repo`id`",        # Backtick substitution
        "https://github.com/owner/repo?token=123",  # Query params
        "https://github.com/owner/repo#fragment",   # URL fragment
        "https://user:pass@github.com/owner/repo",  # Embedded credentials
        "",                                  # Empty
        "   ",                               # Whitespace
    ],
)
def test_validate_github_url_malicious_rejected(malicious_or_invalid_url):
    """Verify non-standard, malicious, or malformed URLs raise RepoSecurityError."""
    with pytest.raises(RepoSecurityError):
        validate_github_url(malicious_or_invalid_url)


def test_clone_repository_security_args(tmp_path, monkeypatch):
    """Verify git clone executes with --depth 1, hooks disabled, and -- separator."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    executed_cmd = None
    executed_kwargs = None

    def mock_subprocess_run(cmd, **kwargs):
        nonlocal executed_cmd, executed_kwargs
        mock_res = MagicMock()
        mock_res.returncode = 0
        if cmd[1] == "clone":
            executed_cmd = cmd
            executed_kwargs = kwargs
            target_dir = Path(cmd[-1])
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / "README.md").write_text("# Hello World")
            (target_dir / ".git").mkdir(parents=True, exist_ok=True)
            mock_res.stdout = ""
            mock_res.stderr = ""
        elif cmd[1] == "rev-parse":
            mock_res.stdout = "abc1234\n"
            mock_res.stderr = ""
        return mock_res

    with patch("subprocess.run", side_effect=mock_subprocess_run):
        result = clone_repository("https://github.com/octocat/Hello-World", force_reclone=True)

    assert executed_cmd is not None
    assert executed_cmd[0] == "git"
    assert executed_cmd[1] == "clone"
    assert "--depth" in executed_cmd
    assert "1" in executed_cmd
    assert "--no-recurse-submodules" in executed_cmd
    assert "-c" in executed_cmd
    assert "core.hooksPath=/dev/null" in executed_cmd
    assert "--" in executed_cmd
    assert executed_kwargs is not None
    assert executed_kwargs.get("env", {}).get("GIT_CLONE_PROTECTION_ACTIVE") == "false"
    assert result["repo_id"] == "octocat_Hello-World"
    assert result["status"] == "ready"


def test_clone_repository_size_cap_enforcement(tmp_path, monkeypatch):
    """Verify repositories exceeding disk size limit are deleted and raise error."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    monkeypatch.setattr(settings, "repos_dir", repos_dir)
    monkeypatch.setattr(settings, "max_clone_size_mb", 1)  # 1 MB cap

    def mock_large_clone(cmd, **kwargs):
        target_dir = Path(cmd[-1])
        target_dir.mkdir(parents=True, exist_ok=True)
        # Create a 2 MB file to exceed 1 MB cap
        (target_dir / "huge_file.dat").write_bytes(b"0" * (2 * 1024 * 1024))
        mock_res = MagicMock()
        mock_res.returncode = 0
        return mock_res

    with patch("subprocess.run", side_effect=mock_large_clone):
        with pytest.raises(RepoSecurityError) as exc_info:
            clone_repository("https://github.com/huge/repo", force_reclone=True)
        assert "exceeds maximum allowable size cap" in str(exc_info.value)

    # Ensure target directory was cleaned up
    assert not (repos_dir / "huge_repo").exists()


def test_ntfs_safe_path_filtering():
    """Verify NTFS invalid characters and reserved device names are detected."""
    from app.core.git_service import _is_ntfs_safe_path

    assert _is_ntfs_safe_path("src/main.py") is True
    assert _is_ntfs_safe_path("README.md") is True
    assert _is_ntfs_safe_path("samarthyaalok_07:25.pdf") is False
    assert _is_ntfs_safe_path("docs/file?.txt") is False
    assert _is_ntfs_safe_path("CON.txt") is False
    assert _is_ntfs_safe_path("trailing_dot.") is False


def test_clone_recovers_from_ntfs_checkout_failure(tmp_path, monkeypatch):
    """Verify clone recovers valid files when checkout hits an NTFS invalid filename."""
    repos_dir = tmp_path / "repos"
    repos_dir.mkdir()
    monkeypatch.setattr(settings, "repos_dir", repos_dir)

    checkout_inputs = []

    def mock_subprocess_run(cmd, **kwargs):
        mock_res = MagicMock()
        if cmd[:2] == ["git", "clone"]:
            target_dir = Path(cmd[-1])
            (target_dir / ".git").mkdir(parents=True, exist_ok=True)
            mock_res.returncode = 128
            mock_res.stderr = "error: invalid path 'samarthyaalok_07:25.pdf'\nfatal: unable to checkout working tree"
            return mock_res
        if cmd[:2] == ["git", "ls-tree"]:
            mock_res.returncode = 0
            mock_res.stdout = b"README.md\x00samarthyaalok_07:25.pdf\x00src/index.js\x00"
            return mock_res
        if cmd[:2] == ["git", "checkout"]:
            checkout_inputs.append(kwargs.get("input", b""))
            target_dir = repos_dir / "Samarthya21_Portfolio-2024-feb"
            (target_dir / "README.md").write_text("# Portfolio")
            (target_dir / "src").mkdir(exist_ok=True)
            (target_dir / "src" / "index.js").write_text("console.log(1);")
            mock_res.returncode = 0
            return mock_res
        if cmd[:2] == ["git", "rev-parse"]:
            mock_res.returncode = 0
            mock_res.stdout = "deadbeef1234\n"
            return mock_res
        mock_res.returncode = 0
        return mock_res

    with patch("subprocess.run", side_effect=mock_subprocess_run):
        res = clone_repository("https://github.com/Samarthya21/Portfolio-2024-feb", force_reclone=True)

    assert res["repo_id"] == "Samarthya21_Portfolio-2024-feb"
    assert res["skipped_files"] == ["samarthyaalok_07:25.pdf"]
    assert res["file_count"] == 2
    assert checkout_inputs == [b"README.md\x00src/index.js\x00"]
