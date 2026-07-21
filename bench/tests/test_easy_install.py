import ast
import importlib.util
import logging
import subprocess
from pathlib import Path

import pytest

from bench.utils.process import redact_argv as shared_redact_argv


EASY_INSTALL_PATH = Path(__file__).parents[2] / "easy-install.py"


@pytest.fixture
def easy_install_module(tmp_path, monkeypatch):
	root_logger = logging.getLogger()
	original_handlers = list(root_logger.handlers)
	original_level = root_logger.level
	for handler in original_handlers:
		root_logger.removeHandler(handler)

	monkeypatch.chdir(tmp_path)
	spec = importlib.util.spec_from_file_location(
		"easy_install_under_test", EASY_INSTALL_PATH
	)
	assert spec is not None
	assert spec.loader is not None
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	module_handlers = [
		handler for handler in root_logger.handlers if handler not in original_handlers
	]

	try:
		yield module
	finally:
		for handler in module_handlers:
			handler.flush()
			handler.close()
			if handler in root_logger.handlers:
				root_logger.removeHandler(handler)
		for handler in original_handlers:
			if handler not in root_logger.handlers:
				root_logger.addHandler(handler)
		root_logger.setLevel(original_level)


def test_create_site_failure_redacts_log_terminal_and_preserves_execution_argv(
	easy_install_module, tmp_path, monkeypatch, capsys
):
	db_marker = "DB_VALUE_MARKER"
	admin_marker = "ADMIN_VALUE_MARKER"
	stdout_marker = "CHILD_STDOUT_MARKER"
	stderr_marker = "CHILD_STDERR_MARKER"
	executed = []

	def fail(argv, **kwargs):
		executed.append((argv.copy(), kwargs.copy()))
		raise subprocess.CalledProcessError(
			17,
			argv,
			output=stdout_marker,
			stderr=stderr_marker,
		)

	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)
	expected_argv = [
		"docker",
		"compose",
		"-p",
		"project-name",
		"exec",
		"backend",
		"bench",
		"new-site",
		"--no-mariadb-socket",
		f"--db-root-password={db_marker}",
		f"--admin-password={admin_marker}",
		"--install-app",
		"erpnext",
		"site.example",
	]

	result = easy_install_module.create_site(
		"site.example",
		"project-name",
		db_marker,
		admin_marker,
		["erpnext"],
	)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	assert executed == [(expected_argv, {"check": True})]
	assert result is None
	for marker in (db_marker, admin_marker, stdout_marker, stderr_marker):
		assert marker not in rendered
	assert rendered.count("<redacted>") >= 4
	assert "exit status 17" in terminal
	assert "exit status 17" in log_text
	assert "CalledProcessError" not in rendered
	assert "Traceback" not in rendered


def test_create_site_failure_never_renders_arbitrary_exception_or_chain(
	easy_install_module, tmp_path, monkeypatch, capsys
):
	class RenderingFailure(RuntimeError):
		def __str__(self):
			return "EXCEPTION_STRING_MARKER"

		def __repr__(self):
			return "EXCEPTION_REPR_MARKER"

	def fail(*_args, **_kwargs):
		try:
			raise ValueError("EXCEPTION_CAUSE_MARKER")
		except ValueError as cause:
			raise RenderingFailure() from cause

	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)

	result = easy_install_module.create_site(
		"site.example",
		"project-name",
		"DB_VALUE_MARKER",
		"ADMIN_VALUE_MARKER",
	)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	assert result is None
	for marker in (
		"DB_VALUE_MARKER",
		"ADMIN_VALUE_MARKER",
		"EXCEPTION_STRING_MARKER",
		"EXCEPTION_REPR_MARKER",
		"EXCEPTION_CAUSE_MARKER",
	):
		assert marker not in rendered
	assert "<redacted>" in terminal
	assert "<redacted>" in log_text
	assert "Traceback" not in rendered


def test_easy_install_keeps_standalone_runtime_boundary():
	tree = ast.parse(EASY_INSTALL_PATH.read_text())
	imports = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Import):
			imports.extend(alias.name.split(".", 1)[0] for alias in node.names)
		elif isinstance(node, ast.ImportFrom) and node.module:
			imports.append(node.module.split(".", 1)[0])

	assert "bench" not in imports


@pytest.mark.parametrize(
	("argv", "expected"),
	[
		(
			[
				"tool",
				"https://account:URL_VALUE_MARKER@example.invalid/org/repo.git"
				"?token=QUERY_VALUE_MARKER&view=summary",
			],
			[
				"tool",
				"https://<redacted>@example.invalid/org/repo.git"
				"?token=<redacted>&view=summary",
			],
		),
		(
			[
				"tool",
				"--remote=https://account:URL_VALUE_MARKER@example.invalid/repo"
				"?access_token=QUERY_VALUE_MARKER",
			],
			[
				"tool",
				"--remote=https://<redacted>@example.invalid/repo"
				"?access_token=<redacted>",
			],
		),
		(
			[
				"tool",
				"https://example.invalid/repo#view=summary"
				"&access_token=FRAGMENT_VALUE_MARKER",
			],
			[
				"tool",
				"https://example.invalid/repo#view=summary"
				"&access_token=<redacted>",
			],
		),
		(
			[
				"tool",
				"https://example.invalid/repo"
				"?view=x%26access_token%3DENCODED_VALUE_MARKER",
				"https://example.invalid/repo"
				"#access_token%3DENCODED_VALUE_MARKER",
			],
			[
				"tool",
				"https://example.invalid/repo?<redacted>",
				"https://example.invalid/repo#<redacted>",
			],
		),
		(
			[
				"tool",
				"https://example.invalid/repo"
				"?access%5Ftoken=ENCODED_KEY_VALUE_MARKER",
			],
			[
				"tool",
				"https://example.invalid/repo?access%5Ftoken=<redacted>",
			],
		),
	],
)
def test_standalone_redactor_matches_shared_url_contract(
	easy_install_module, argv, expected
):
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original


@pytest.mark.parametrize(
	("argv", "expected"),
	[
		(
			[
				"tool",
				"--admin-password",
				"ADMIN_VALUE_MARKER",
				"--format",
				"json",
			],
			[
				"tool",
				"--admin-password",
				"<redacted>",
				"--format",
				"json",
			],
		),
		(
			["tool", "--db-root-password=DB_VALUE_MARKER"],
			["tool", "--db-root-password=<redacted>"],
		),
	],
)
def test_standalone_redactor_matches_shared_long_option_contract(
	easy_install_module, argv, expected
):
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original


def test_standalone_redactor_matches_shared_environment_contract(
	easy_install_module,
):
	argv = [
		"tool",
		"ACCESS_TOKEN=ENV_VALUE_MARKER",
		"REMOTE_URL=https://account:URL_VALUE_MARKER@example.invalid/repo"
		"?token=QUERY_VALUE_MARKER",
	]
	expected = [
		"tool",
		"ACCESS_TOKEN=<redacted>",
		"REMOTE_URL=https://<redacted>@example.invalid/repo?token=<redacted>",
	]
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original


@pytest.mark.parametrize(
	("argv", "expected"),
	[
		(
			["tool", "set-admin-password", "POSITIONAL_VALUE_MARKER"],
			["tool", "set-admin-password", "<redacted>"],
		),
		(
			[
				"tool",
				"set-password",
				"account-name",
				"POSITIONAL_VALUE_MARKER",
			],
			["tool", "set-password", "account-name", "<redacted>"],
		),
	],
)
def test_standalone_redactor_matches_shared_positional_contract(
	easy_install_module, argv, expected
):
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original


def test_standalone_redactor_matches_shared_control_character_contract(
	easy_install_module,
):
	argv = ["tool", "line one\nline two\r\t\x1b"]
	expected = ["tool", "line one\\nline two\\r\\t\\x1b"]
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original
