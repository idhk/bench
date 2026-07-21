import ast
import importlib.util
import logging
import subprocess
import sys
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

	with pytest.raises(SystemExit) as raised:
		easy_install_module.create_site(
			"site.example",
			"project-name",
			db_marker,
			admin_marker,
			["erpnext"],
		)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	assert executed == [
		(
			expected_argv,
			{
				"check": True,
				"stdout": subprocess.DEVNULL,
				"stderr": subprocess.DEVNULL,
			},
		)
	]
	safe_exit = raised.value
	safe_exit_text = f"{safe_exit!s}\n{safe_exit!r}\n{safe_exit.args!r}"
	assert safe_exit.code == 17
	assert safe_exit.args == (17,)
	assert safe_exit.__cause__ is None
	assert safe_exit.__context__ is None
	for marker in (db_marker, admin_marker, stdout_marker, stderr_marker):
		assert marker not in rendered
		assert marker not in safe_exit_text
	assert rendered.count("<redacted>") >= 4
	assert "exit status 17" in terminal
	assert "exit status 17" in log_text
	assert "CalledProcessError" not in rendered
	assert "Traceback" not in rendered


def test_create_site_failure_redacts_raw_and_encoded_semicolon_urls(
	easy_install_module, tmp_path, monkeypatch, capsys
):
	urls = [
		"https://example.invalid/repo?view=summary;token=RAW_QUERY_MARKER",
		"https://example.invalid/repo#view=summary;token=RAW_FRAGMENT_MARKER",
		"https://example.invalid/repo"
		"?view=summary%3Btoken=ENCODED_QUERY_MARKER",
		"https://example.invalid/repo"
		"#view=summary%3Btoken=ENCODED_FRAGMENT_MARKER",
	]
	executed = []

	def fail(argv, **kwargs):
		executed.append((argv.copy(), kwargs.copy()))
		raise subprocess.CalledProcessError(19, argv)

	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)

	with pytest.raises(SystemExit) as raised:
		easy_install_module.create_site(
			"site.example",
			"project-name",
			"DB_VALUE_MARKER",
			"ADMIN_VALUE_MARKER",
			urls,
		)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	assert raised.value.code == 19
	assert raised.value.__cause__ is None
	assert raised.value.__context__ is None
	assert [executed[0][0][index] for index in (12, 14, 16, 18)] == urls
	assert executed[0][1] == {
		"check": True,
		"stdout": subprocess.DEVNULL,
		"stderr": subprocess.DEVNULL,
	}
	for marker in (
		"RAW_QUERY_MARKER",
		"RAW_FRAGMENT_MARKER",
		"ENCODED_QUERY_MARKER",
		"ENCODED_FRAGMENT_MARKER",
		"DB_VALUE_MARKER",
		"ADMIN_VALUE_MARKER",
	):
		assert marker not in rendered
	assert "https://example.invalid/repo?<redacted>" in terminal
	assert "https://example.invalid/repo#<redacted>" in terminal
	assert "https://example.invalid/repo?<redacted>" in log_text
	assert "https://example.invalid/repo#<redacted>" in log_text
	assert "Traceback" not in rendered


def test_create_site_failure_redacts_prefixed_url_tokens(
	easy_install_module, tmp_path, monkeypatch, capsys
):
	urls = [
		" https://account:SPACE_AUTH_MARKER@example.invalid/repo"
		"?token=SPACE_QUERY_MARKER",
		"\thttps://account:TAB_AUTH_MARKER@example.invalid/repo"
		"?token=TAB_QUERY_MARKER",
		"\x1bhttps://account:ESC_AUTH_MARKER@example.invalid/repo"
		"?token=ESC_QUERY_MARKER",
		"\u2003https://account:UNICODE_SPACE_AUTH_MARKER@example.invalid/repo"
		"?token=UNICODE_SPACE_QUERY_MARKER",
		"\u200bhttps://account:FORMAT_AUTH_MARKER@example.invalid/repo"
		"?token=FORMAT_QUERY_MARKER",
	]
	executed = []

	def fail(argv, **kwargs):
		executed.append(argv.copy())
		raise subprocess.CalledProcessError(29, argv)

	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)

	with pytest.raises(SystemExit) as raised:
		easy_install_module.create_site(
			"site.example",
			"project-name",
			"DB_VALUE_MARKER",
			"ADMIN_VALUE_MARKER",
			urls,
		)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	assert raised.value.code == 29
	assert raised.value.__cause__ is None
	assert raised.value.__context__ is None
	assert [executed[0][index] for index in (12, 14, 16, 18, 20)] == urls
	for marker in (
		"SPACE_AUTH_MARKER",
		"SPACE_QUERY_MARKER",
		"TAB_AUTH_MARKER",
		"TAB_QUERY_MARKER",
		"ESC_AUTH_MARKER",
		"ESC_QUERY_MARKER",
		"UNICODE_SPACE_AUTH_MARKER",
		"UNICODE_SPACE_QUERY_MARKER",
		"FORMAT_AUTH_MARKER",
		"FORMAT_QUERY_MARKER",
		"DB_VALUE_MARKER",
		"ADMIN_VALUE_MARKER",
	):
		assert marker not in rendered
	assert terminal.count("<redacted>") >= 7
	assert log_text.count("<redacted>") >= 7
	assert "Traceback" not in rendered


def test_create_site_failure_never_renders_arbitrary_exception_or_chain(
	easy_install_module, tmp_path, monkeypatch, capsys
):
	class RenderingFailure(OSError):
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

	with pytest.raises(SystemExit) as raised:
		easy_install_module.create_site(
			"site.example",
			"project-name",
			"DB_VALUE_MARKER",
			"ADMIN_VALUE_MARKER",
		)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	safe_exit = raised.value
	safe_exit_text = f"{safe_exit!s}\n{safe_exit!r}\n{safe_exit.args!r}"
	assert safe_exit.code == 1
	assert safe_exit.args == (1,)
	assert safe_exit.__cause__ is None
	assert safe_exit.__context__ is None
	for marker in (
		"DB_VALUE_MARKER",
		"ADMIN_VALUE_MARKER",
		"EXCEPTION_STRING_MARKER",
		"EXCEPTION_REPR_MARKER",
		"EXCEPTION_CAUSE_MARKER",
	):
		assert marker not in rendered
		assert marker not in safe_exit_text
	assert "<redacted>" in terminal
	assert "<redacted>" in log_text
	assert "exit status 1" in terminal
	assert "exit status 1" in log_text
	assert "Traceback" not in rendered


@pytest.mark.parametrize(
	"returncode",
	[0, True, False, None, "INVALID_RETURN_CODE_MARKER"],
)
def test_create_site_normalizes_invalid_child_returncodes(
	easy_install_module, tmp_path, monkeypatch, capsys, returncode
):
	def fail(argv, **_kwargs):
		raise subprocess.CalledProcessError(returncode, argv)

	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)

	with pytest.raises(SystemExit) as raised:
		easy_install_module.create_site(
			"site.example",
			"project-name",
			"DB_VALUE_MARKER",
			"ADMIN_VALUE_MARKER",
		)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	assert raised.value.code == 1
	assert raised.value.args == (1,)
	assert raised.value.__cause__ is None
	assert raised.value.__context__ is None
	assert "exit status 1" in terminal
	assert "exit status 1" in log_text
	assert "INVALID_RETURN_CODE_MARKER" not in rendered


def test_create_site_does_not_catch_unexpected_programming_errors(
	easy_install_module, monkeypatch
):
	error = RuntimeError("unexpected programming error")

	def fail(*_args, **_kwargs):
		raise error

	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)

	with pytest.raises(RuntimeError) as raised:
		easy_install_module.create_site(
			"site.example",
			"project-name",
			"DB_VALUE_MARKER",
			"ADMIN_VALUE_MARKER",
		)

	assert raised.value is error


@pytest.mark.parametrize("exit_status", [0, 23])
def test_create_site_discards_real_child_output_on_success_and_failure(
	easy_install_module, tmp_path, monkeypatch, capfd, exit_status
):
	stdout_marker = "REAL_CHILD_STDOUT_MARKER"
	stderr_marker = "REAL_CHILD_STDERR_MARKER"
	real_run = subprocess.run
	observed_options = []

	def run_child(_argv, **kwargs):
		observed_options.append(kwargs.copy())
		return real_run(
			[
				sys.executable,
				"-c",
				"import sys; "
				f"print({stdout_marker!r}, flush=True); "
				f"print({stderr_marker!r}, file=sys.stderr, flush=True); "
				f"raise SystemExit({exit_status})",
			],
			**kwargs,
		)

	monkeypatch.setattr(easy_install_module.subprocess, "run", run_child)

	if exit_status:
		with pytest.raises(SystemExit) as raised:
			easy_install_module.create_site(
				"site.example",
				"project-name",
				"DB_VALUE_MARKER",
				"ADMIN_VALUE_MARKER",
			)
	else:
		result = easy_install_module.create_site(
			"site.example",
			"project-name",
			"DB_VALUE_MARKER",
			"ADMIN_VALUE_MARKER",
		)

	captured = capfd.readouterr()
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = captured.out + captured.err + log_text
	for marker in (
		stdout_marker,
		stderr_marker,
		"DB_VALUE_MARKER",
		"ADMIN_VALUE_MARKER",
	):
		assert marker not in rendered
	assert observed_options == [
		{
			"check": True,
			"stdout": subprocess.DEVNULL,
			"stderr": subprocess.DEVNULL,
		}
	]
	if exit_status:
		assert raised.value.code == 23
		assert raised.value.args == (23,)
		assert raised.value.__cause__ is None
		assert raised.value.__context__ is None
		assert "exit status 23" in captured.out
		assert "exit status 23" in log_text
		assert "<redacted>" in captured.out
		assert "<redacted>" in log_text
	else:
		assert result is None
		assert "New site creation completed" in log_text
		assert "Bench site creation failed" not in rendered


def test_setup_prod_stops_on_create_site_failure_without_disclosing_secrets(
	easy_install_module, tmp_path, monkeypatch, capsys
):
	db_marker = "SETUP_DB_VALUE_MARKER"
	admin_marker = "SETUP_ADMIN_VALUE_MARKER"
	stdout_marker = "SETUP_CHILD_STDOUT_MARKER"
	stderr_marker = "SETUP_CHILD_STDERR_MARKER"
	first_site = "first.example"
	later_site = "later.example"
	started = []
	executed = []

	def start_prod(**kwargs):
		started.append(kwargs)
		return db_marker, admin_marker

	def fail(argv, **kwargs):
		executed.append((argv.copy(), kwargs.copy()))
		raise subprocess.CalledProcessError(
			31,
			argv,
			output=stdout_marker,
			stderr=stderr_marker,
		)

	monkeypatch.setattr(easy_install_module, "start_prod", start_prod)
	monkeypatch.setattr(easy_install_module.subprocess, "run", fail)

	with pytest.raises(SystemExit) as raised:
		easy_install_module.setup_prod(
			project="project-name",
			sites=[first_site, later_site],
			email="operator@example.invalid",
			cronstring="0 2 * * *",
			apps=["erpnext"],
		)

	terminal = capsys.readouterr().out
	log_text = (tmp_path / "easy-install.log").read_text()
	rendered = terminal + log_text
	safe_exit = raised.value
	safe_exit_text = f"{safe_exit!s}\n{safe_exit!r}\n{safe_exit.args!r}"
	assert safe_exit.code == 31
	assert safe_exit.args == (31,)
	assert safe_exit.__cause__ is None
	assert safe_exit.__context__ is None
	assert len(started) == 1
	assert len(executed) == 1
	assert first_site in executed[0][0]
	assert later_site not in executed[0][0]
	assert executed[0][1] == {
		"check": True,
		"stdout": subprocess.DEVNULL,
		"stderr": subprocess.DEVNULL,
	}
	for marker in (db_marker, admin_marker, stdout_marker, stderr_marker):
		assert marker not in rendered
		assert marker not in safe_exit_text
	assert first_site in terminal
	assert later_site not in rendered
	assert "MariaDB root password is" not in rendered
	assert "Site administrator password is" not in rendered
	assert "Passwords are stored in" not in rendered
	assert "New site creation completed" not in rendered
	assert "exit status 31" in terminal
	assert "exit status 31" in log_text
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


def test_standalone_redactor_matches_shared_prefixed_url_contract(
	easy_install_module,
):
	argv = [
		"tool",
		" https://account:SPACE_AUTH_MARKER@example.invalid/repo"
		"?token=SPACE_QUERY_MARKER",
		"\thttps://account:TAB_AUTH_MARKER@example.invalid/repo"
		"?token=TAB_QUERY_MARKER",
		"\x1bhttps://account:ESC_AUTH_MARKER@example.invalid/repo"
		"?token=ESC_QUERY_MARKER",
		"\u2003https://account:UNICODE_SPACE_AUTH_MARKER@example.invalid/repo"
		"?token=UNICODE_SPACE_QUERY_MARKER",
		"\u200bhttps://account:FORMAT_AUTH_MARKER@example.invalid/repo"
		"?token=FORMAT_QUERY_MARKER",
		"https://account:STANDARD_AUTH_MARKER@example.invalid/repo"
		"?token=STANDARD_QUERY_MARKER&view=summary",
		"\x1bordinary\targument",
		"\u200bordinary-format-argument",
	]
	expected = [
		"tool",
		"<redacted>",
		"<redacted>",
		"<redacted>",
		"<redacted>",
		"<redacted>",
		"https://<redacted>@example.invalid/repo"
		"?token=<redacted>&view=summary",
		"\\x1bordinary\\targument",
		"\\u200bordinary-format-argument",
	]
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


@pytest.mark.parametrize(
	"name",
	[
		"accesskey",
		"accesstoken",
		"apikey",
		"apitoken",
		"authtoken",
		"bearertoken",
		"clientsecret",
		"idtoken",
		"oauthtoken",
		"privatekey",
		"refreshtoken",
		"secretkey",
		"apiKey",
		"ClientSecret",
		"APIKey",
		"OAuthToken",
		"dbrootpassword",
		"adminpassword",
		"servicepasswd",
		"clienttoken",
		"adminsecret",
		"servicecredential",
		"backupcredentials",
	],
)
def test_standalone_redactor_matches_shared_compact_name_contract(
	easy_install_module, name
):
	argv = ["tool", f"--{name}=COMPACT_NAME_MARKER"]
	expected = ["tool", f"--{name}=<redacted>"]
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original


def test_standalone_redactor_preserves_c08_non_sensitive_names(
	easy_install_module,
):
	argv = [
		"tool",
		"-p",
		"ordinary-short-value",
		"--monkey=ordinary-animal",
		"--cachekey=ordinary-cache",
		"--secretary=ordinary-role",
		"--tokenizer=ordinary-parser",
		"--passwordless=ordinary-login",
	]
	original = argv.copy()

	assert shared_redact_argv(argv) == original
	assert easy_install_module._redact_argv(argv) == original
	assert argv == original


def test_standalone_redactor_matches_shared_c08_context_vector(
	easy_install_module,
):
	argv = [
		"tool",
		"--apiKey",
		"OPTION_SEPARATE_MARKER",
		"--APIKey=OPTION_EQUAL_MARKER",
		"ACCESSKEY=ENV_MARKER",
		"https://example.invalid/repo?authToken=QUERY_MARKER"
		"#clientSecret=FRAGMENT_MARKER",
		"-p",
		"ordinary-short-value",
		"--monkey=ordinary-animal",
	]
	expected = [
		"tool",
		"--apiKey",
		"<redacted>",
		"--APIKey=<redacted>",
		"ACCESSKEY=<redacted>",
		"https://example.invalid/repo?authToken=<redacted>"
		"#clientSecret=<redacted>",
		"-p",
		"ordinary-short-value",
		"--monkey=ordinary-animal",
	]
	original = argv.copy()

	assert shared_redact_argv(argv) == expected
	assert easy_install_module._redact_argv(argv) == expected
	assert argv == original


def test_standalone_redactor_matches_shared_generic_suffix_context_vector(
	easy_install_module,
):
	argv = [
		"tool",
		"--dbrootpassword",
		"OPTION_SEPARATE_MARKER",
		"--adminpassword=OPTION_EQUAL_MARKER",
		"CLIENTTOKEN=ENV_MARKER",
		"https://example.invalid/repo?adminsecret=QUERY_MARKER&view=summary"
		"#servicecredential=FRAGMENT_MARKER&section=docs",
		"--monkey=ordinary-animal",
		"--cachekey=ordinary-cache",
		"--secretary=ordinary-role",
		"--tokenizer=ordinary-parser",
		"--passwordless=ordinary-login",
	]
	expected = [
		"tool",
		"--dbrootpassword",
		"<redacted>",
		"--adminpassword=<redacted>",
		"CLIENTTOKEN=<redacted>",
		"https://example.invalid/repo?adminsecret=<redacted>&view=summary"
		"#servicecredential=<redacted>&section=docs",
		"--monkey=ordinary-animal",
		"--cachekey=ordinary-cache",
		"--secretary=ordinary-role",
		"--tokenizer=ordinary-parser",
		"--passwordless=ordinary-login",
	]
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


def test_standalone_redactor_matches_shared_c09_semicolon_vector(
	easy_install_module,
):
	argv = [
		"tool",
		"https://example.invalid/repo?view=summary&token=STANDARD_MARKER",
		"https://example.invalid/repo?view=summary",
		"https://example.invalid/repo?view=summary;token=RAW_QUERY_MARKER",
		"https://example.invalid/repo#view=summary;token=RAW_FRAGMENT_MARKER",
		"https://example.invalid/repo"
		"?view=summary%3Btoken=ENCODED_QUERY_MARKER",
		"https://example.invalid/repo"
		"#view=summary%3Btoken=ENCODED_FRAGMENT_MARKER",
	]
	expected = [
		"tool",
		"https://example.invalid/repo?view=summary&token=<redacted>",
		"https://example.invalid/repo?view=summary",
		"https://example.invalid/repo?<redacted>",
		"https://example.invalid/repo#<redacted>",
		"https://example.invalid/repo?<redacted>",
		"https://example.invalid/repo#<redacted>",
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
