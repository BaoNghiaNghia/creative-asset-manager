import os
import sys

from deploy.tools.production_env import main


def _environment_file(tmp_path):
    path = tmp_path / "production.env"
    path.write_text(
        "\n".join(
            (
                "APP_ENV=production",
                "GEMINI_MODEL_LIMITS='{\"gemini-test\":{\"rpm\":1,\"tpm\":2,\"rpd\":3}}'",
                "OPENSEARCH_JAVA_OPTS=-Xms512m -Xmx1g",
                "TEST_SECRET=secret-value",
            )
        ),
        encoding="utf-8",
    )
    path.chmod(0o600)
    return path


def test_run_redacted_preserves_values_without_shell_evaluation(tmp_path, capsys):
    path = _environment_file(tmp_path)
    code = (
        "import json,os;"
        "print(json.loads(os.environ['GEMINI_MODEL_LIMITS'])['gemini-test']['rpd']);"
        "print(len(os.environ['OPENSEARCH_JAVA_OPTS'].split()));"
        "print(os.environ['TEST_SECRET'])"
    )

    result = main(
        [
            "run-redacted",
            "--env-file",
            str(path),
            "--expected-owner-uid",
            str(os.getuid()),
            "--",
            sys.executable,
            "-c",
            code,
        ]
    )

    output = capsys.readouterr()
    assert result == 0
    assert output.out.splitlines() == ["3", "2", "[redacted]"]
    assert "secret-value" not in output.out


def test_run_quiet_keeps_success_output_hidden(tmp_path, capsys):
    path = _environment_file(tmp_path)

    result = main(
        [
            "run-quiet",
            "--env-file",
            str(path),
            "--expected-owner-uid",
            str(os.getuid()),
            "--",
            sys.executable,
            "-c",
            "print('hidden')",
        ]
    )

    output = capsys.readouterr()
    assert result == 0
    assert output.out == ""
    assert output.err == ""


def test_retire_managed_storage_env_is_exact_atomic_and_idempotent(tmp_path, capsys):
    path = _environment_file(tmp_path)
    original = path.read_bytes()
    original += b"\n# Preserve this comment\nGOOGLE_MANAGED_STORAGE_ACCESS_TOKEN=old-test-access\nGOOGLE_MANAGED_STORAGE_REFRESH_TOKEN=old-test-refresh\nGOOGLE_CLIENT_SECRET=retained-test-client\n"
    path.write_bytes(original)
    args = ["retire-managed-storage-env", "--env-file", str(path), "--expected-owner-uid", str(os.getuid())]
    assert main(args) == 0
    assert path.read_bytes() == original
    assert "Dry run" in capsys.readouterr().out
    assert main(args + ["--apply"]) == 0
    output = capsys.readouterr().out
    assert "Removed 2" in output
    assert "old-test-" not in output and "retained-test-" not in output
    expected = original.replace(b"GOOGLE_MANAGED_STORAGE_ACCESS_TOKEN=old-test-access\n", b"").replace(b"GOOGLE_MANAGED_STORAGE_REFRESH_TOKEN=old-test-refresh\n", b"")
    assert path.read_bytes() == expected
    assert path.stat().st_mode & 0o777 == 0o600
    assert main(args + ["--apply"]) == 0
    assert path.read_bytes() == expected
    assert "No change needed" in capsys.readouterr().out


def test_retire_managed_storage_env_rejects_symbolic_link(tmp_path, capsys):
    path = _environment_file(tmp_path)
    alias = tmp_path / "alias.env"
    alias.symlink_to(path)
    assert main(["retire-managed-storage-env", "--env-file", str(alias), "--expected-owner-uid", str(os.getuid()), "--apply"]) == 2
    assert "symbolic link" in capsys.readouterr().err
