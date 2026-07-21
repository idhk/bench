import json
import logging
import os
import shlex
import subprocess
import sys

import pytest

import bench
from bench import PROJECT_NAME
from bench.exceptions import CommandFailedError, InvalidRemoteException
from bench.utils import exec_cmd, get_cmd_output, is_valid_frappe_branch, run_playbook
from bench.utils.process import (
	ProcessExecutionError,
	format_safe_exception,
	redact_argv,
	run_checked,
	run_process,
)


def test_run_checked_preserves_argument_boundaries_and_captures_text(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	spaced_argument = test_root / "directory with spaces"
	assert spaced_argument.parent == test_root

	result = run_checked(
		[
			sys.executable,
			"-c",
			"import json, sys; print(json.dumps(sys.argv[1:]))",
			str(spaced_argument),
		],
		capture_output=True,
	)

	assert json.loads(result.stdout) == [str(spaced_argument)]


@pytest.mark.parametrize("runner", [run_process, run_checked])
def test_process_runners_can_merge_captured_stderr_into_stdout(runner):
	result = runner(
		[
			sys.executable,
			"-c",
			"import sys; print('stdout', flush=True); "
			"print('stderr', file=sys.stderr, flush=True)",
		],
		capture_output=True,
		merge_stderr=True,
	)

	assert result.stdout.splitlines() == ["stdout", "stderr"]
	assert result.stderr is None


def test_run_checked_copies_environment_with_caller_precedence(monkeypatch):
	variable = "BENCH_TEST_PROCESS_ENV"
	monkeypatch.setenv(variable, "parent-value")
	overrides = {variable: "caller-value"}
	original = overrides.copy()

	result = run_checked(
		[
			sys.executable,
			"-c",
			f"import os; print(os.environ[{variable!r}])",
		],
		env=overrides,
		capture_output=True,
	)

	assert result.stdout.strip() == "caller-value"
	assert overrides == original
	assert os.environ[variable] == "parent-value"


@pytest.mark.parametrize(
	("argv", "expected"),
	[
		(
			["tool", "--admin-password", "VALUE_TO_HIDE", "--format", "json"],
			["tool", "--admin-password", "<redacted>", "--format", "json"],
		),
		(
			["tool", "--api_token=VALUE_TO_HIDE", "--cache-key=visible"],
			["tool", "--api_token=<redacted>", "--cache-key=visible"],
		),
		(
			[
				"tool",
				"--remote=https://account:VALUE_TO_HIDE@example.invalid/repo"
				"?token=VALUE_TO_HIDE",
			],
			[
				"tool",
				"--remote=https://<redacted>@example.invalid/repo"
				"?token=<redacted>",
			],
		),
	],
)
def test_redact_argv_handles_sensitive_long_options_without_mutating(argv, expected):
	original = argv.copy()

	assert redact_argv(argv) == expected
	assert argv == original


def test_redact_argv_normalizes_camel_and_compact_sensitive_names():
	argv = [
		"tool",
		"--apiKey",
		"OPTION_SEPARATE_MARKER",
		"--APIKey=OPTION_EQUAL_MARKER",
		"ACCESSKEY=ENV_MARKER",
		"https://example.invalid/repo?authToken=QUERY_MARKER"
		"#clientSecret=FRAGMENT_MARKER",
		"config",
		"set-common-config",
		"-c",
		"privateKey",
		"CONFIG_PAIR_MARKER",
		"-p",
		"ordinary-short-value",
		"--monkey=ordinary-animal",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"tool",
		"--apiKey",
		"<redacted>",
		"--APIKey=<redacted>",
		"ACCESSKEY=<redacted>",
		"https://example.invalid/repo?authToken=<redacted>"
		"#clientSecret=<redacted>",
		"config",
		"set-common-config",
		"-c",
		"privateKey",
		"<redacted>",
		"-p",
		"ordinary-short-value",
		"--monkey=ordinary-animal",
	]
	assert argv == original


def test_redact_argv_recognizes_core_compact_suffixes_without_false_positives():
	argv = [
		"tool",
		"--dbrootpassword",
		"OPTION_SEPARATE_MARKER",
		"--servicepasswd=OPTION_EQUAL_MARKER",
		"CLIENTTOKEN=ENV_MARKER",
		"https://example.invalid/repo?adminsecret=QUERY_MARKER&view=summary"
		"#servicecredential=FRAGMENT_MARKER&section=docs",
		'{"dbcredentials":"JSON_MARKER","passwordless":"ordinary-json"}',
		"config",
		"set-common-config",
		"-c",
		"backupcredentials",
		"CONFIG_PAIR_MARKER",
		"-c",
		"tokenizer",
		"ordinary-config",
		"--monkey=ordinary-animal",
		"--cachekey=ordinary-cache",
		"--secretary=ordinary-role",
		"--tokenizer=ordinary-parser",
		"--passwordless=ordinary-login",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"tool",
		"--dbrootpassword",
		"<redacted>",
		"--servicepasswd=<redacted>",
		"CLIENTTOKEN=<redacted>",
		"https://example.invalid/repo?adminsecret=<redacted>&view=summary"
		"#servicecredential=<redacted>&section=docs",
		'{"dbcredentials": "<redacted>", "passwordless": "ordinary-json"}',
		"config",
		"set-common-config",
		"-c",
		"backupcredentials",
		"<redacted>",
		"-c",
		"tokenizer",
		"ordinary-config",
		"--monkey=ordinary-animal",
		"--cachekey=ordinary-cache",
		"--secretary=ordinary-role",
		"--tokenizer=ordinary-parser",
		"--passwordless=ordinary-login",
	]
	assert argv == original


def test_redact_argv_handles_urls_environment_assignments_and_control_characters():
	argv = [
		"tool",
		"ACCESS_TOKEN=VALUE_TO_HIDE",
		"https://account:VALUE_TO_HIDE@git.example.invalid/org/repo.git"
		"?token=VALUE_TO_HIDE&view=summary",
		"line one\nline two\r\x1b",
	]

	assert redact_argv(argv) == [
		"tool",
		"ACCESS_TOKEN=<redacted>",
		"https://<redacted>@git.example.invalid/org/repo.git"
		"?token=<redacted>&view=summary",
		"line one\\nline two\\r\\x1b",
	]


def test_redact_argv_fails_closed_for_prefixed_urls_and_escapes_non_urls():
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
	original = argv.copy()

	assert redact_argv(argv) == [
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
	assert argv == original


def test_redact_argv_redacts_query_like_url_fragments_without_mutating_input():
	argv = [
		"tool",
		"https://example.invalid/org/repo.git#view=summary"
		"&access_token=FRAGMENT_TOKEN&client_secret=FRAGMENT_SECRET"
		"&note=line-one\nline-two",
		"https://example.invalid/org/repo.git#release-notes",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"tool",
		"https://example.invalid/org/repo.git#view=summary"
		"&access_token=<redacted>&client_secret=<redacted>"
		"&note=line-oneline-two",
		"https://example.invalid/org/repo.git#release-notes",
	]
	assert argv == original


def test_redact_argv_fails_safe_for_ambiguous_fragments_but_keeps_plain_anchors():
	argv = [
		"tool",
		"https://example.invalid/repo#access_token=VALUE_TO_HIDE&opaque",
		"https://example.invalid/repo#view=summary&opaque",
		"https://example.invalid/repo#access_token%3DVALUE_TO_HIDE",
		"https://example.invalid/repo#section&subsection",
	]

	assert redact_argv(argv) == [
		"tool",
		"https://example.invalid/repo#<redacted>",
		"https://example.invalid/repo#<redacted>",
		"https://example.invalid/repo#<redacted>",
		"https://example.invalid/repo#section&subsection",
	]


def test_redact_argv_fails_safe_for_percent_encoded_query_separators():
	argv = [
		"tool",
		"https://example.invalid/repo?access_token%3DQUERY_MARKER",
		"https://example.invalid/repo?view=x%26access_token%3DQUERY_MARKER",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"tool",
		"https://example.invalid/repo?<redacted>",
		"https://example.invalid/repo?<redacted>",
	]
	assert argv == original


def test_redact_argv_fails_closed_for_raw_and_encoded_semicolon_components():
	argv = [
		"tool",
		"https://example.invalid/repo?view=summary&token=STANDARD_MARKER",
		"https://example.invalid/repo?view=summary",
		"https://example.invalid/repo?view=summary;token=RAW_QUERY_MARKER",
		"https://example.invalid/repo#view=summary;token=RAW_FRAGMENT_MARKER",
		"https://example.invalid/repo?view=summary%3Btoken=ENCODED_QUERY_MARKER",
		"https://example.invalid/repo#view=summary%3Btoken=ENCODED_FRAGMENT_MARKER",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"tool",
		"https://example.invalid/repo?view=summary&token=<redacted>",
		"https://example.invalid/repo?view=summary",
		"https://example.invalid/repo?<redacted>",
		"https://example.invalid/repo#<redacted>",
		"https://example.invalid/repo?<redacted>",
		"https://example.invalid/repo#<redacted>",
	]
	assert argv == original


@pytest.mark.parametrize(
	("url", "expected"),
	[
		(
			"https://example.invalid/repo?view=summary&access_token=STANDARD_MARKER",
			"https://example.invalid/repo?view=summary&access_token=<redacted>",
		),
		(
			"https://example.invalid/repo?access%5Ftoken=ENCODED_KEY_MARKER",
			"https://example.invalid/repo?access%5Ftoken=<redacted>",
		),
		(
			"https://example.invalid/repo?view=hello%20world"
			"&redirect=https%3A%2F%2Fmirror.invalid/repo#release%20notes",
			"https://example.invalid/repo?view=hello%20world"
			"&redirect=https%3A%2F%2Fmirror.invalid/repo#release%20notes",
		),
		(
			"https://account:USERINFO_MARKER@example.invalid/repo?view=summary",
			"https://<redacted>@example.invalid/repo?view=summary",
		),
	],
)
def test_redact_argv_handles_unambiguous_url_components_without_mutating(
	url, expected
):
	argv = ["tool", url]
	original = argv.copy()

	assert redact_argv(argv) == ["tool", expected]
	assert argv == original


def test_redact_argv_fails_closed_for_malformed_urls_without_mutating_input():
	argv = [
		"git",
		"clone",
		"https://account:MALFORMED_URL_SECRET@[broken/repo",
		"https:///repo?access_token=INCOMPLETE_AUTHORITY_SECRET",
		"not a URL://ordinary argument",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"git",
		"clone",
		"<redacted>",
		"<redacted>",
		"not a URL://ordinary argument",
	]
	assert argv == original


@pytest.mark.parametrize(
	("argv", "expected"),
	[
		(
			["tool", "set-admin-password", "VALUE_TO_HIDE"],
			["tool", "set-admin-password", "<redacted>"],
		),
		(
			["tool", "set-password", "account-name", "VALUE_TO_HIDE"],
			["tool", "set-password", "account-name", "<redacted>"],
		),
	],
)
def test_redact_argv_handles_known_positional_password_commands(argv, expected):
	original = argv.copy()

	assert redact_argv(argv) == expected
	assert argv == original


def test_redact_argv_handles_repeated_set_common_config_pairs():
	argv = [
		"bench",
		"config",
		"set-common-config",
		"--config",
		"developer_mode",
		"1",
		"-c",
		"db_password",
		"VALUE_TO_HIDE",
		"--config",
		"api_token",
		"SECOND_VALUE_TO_HIDE",
	]
	original = argv.copy()

	assert redact_argv(argv) == [
		"bench",
		"config",
		"set-common-config",
		"--config",
		"developer_mode",
		"1",
		"-c",
		"db_password",
		"<redacted>",
		"--config",
		"api_token",
		"<redacted>",
	]
	assert argv == original


def test_redact_argv_does_not_treat_unrelated_short_c_as_secret():
	argv = ["python", "-c", "db_password", "VISIBLE_VALUE"]

	assert redact_argv(argv) == argv


def test_format_safe_exception_does_not_render_unknown_exception_text_or_chain():
	marker = (
		"UNKNOWN_MARKER https://account:password@example.invalid/repo"
		"?token=query-secret\nforged-line"
	)
	try:
		try:
			raise ValueError("CAUSE_MARKER")
		except ValueError as cause:
			raise RuntimeError(marker) from cause
	except RuntimeError as error:
		rendered = format_safe_exception(error)

	assert rendered == "RuntimeError"
	assert "UNKNOWN_MARKER" not in rendered
	assert "password" not in rendered
	assert "query-secret" not in rendered
	assert "CAUSE_MARKER" not in rendered
	assert "\n" not in rendered


def test_format_safe_exception_renders_only_safe_subprocess_metadata():
	argv = [
		"git",
		"clone",
		"https://account:URL_PASSWORD@example.invalid/org/repo.git"
		"?token=QUERY_TOKEN",
		"line-one\nline-two",
	]
	original = argv.copy()
	error = subprocess.CalledProcessError(
		23,
		argv,
		output="STDOUT_MARKER",
		stderr="STDERR_MARKER",
	)
	error.__cause__ = RuntimeError("CAUSE_MARKER")

	rendered = format_safe_exception(error)

	assert rendered.startswith("CalledProcessError (exit status 23; argv=[")
	assert "<redacted>" in rendered
	assert "URL_PASSWORD" not in rendered
	assert "QUERY_TOKEN" not in rendered
	assert "STDOUT_MARKER" not in rendered
	assert "STDERR_MARKER" not in rendered
	assert "CAUSE_MARKER" not in rendered
	assert "\n" not in rendered
	assert r"\n" in rendered
	assert argv == original


def test_format_safe_exception_omits_raw_string_commands():
	error = subprocess.CalledProcessError(
		7,
		"git clone https://account:RAW_SECRET@example.invalid/repo MARKER\n",
		output="OUTPUT_MARKER",
		stderr="ERROR_MARKER",
	)

	rendered = format_safe_exception(error)

	assert rendered == "CalledProcessError (exit status 7)"
	assert "RAW_SECRET" not in rendered
	assert "MARKER" not in rendered
	assert "\n" not in rendered


def test_invalid_frappe_branch_error_does_not_echo_remote_or_branch(monkeypatch):
	remote = (
		"https://account:REMOTE_PASSWORD@example.invalid/frappe.git"
		"?token=REMOTE_TOKEN"
	)
	branch = "BRANCH_MARKER"
	monkeypatch.setattr("git.cmd.Git.ls_remote", lambda *_args, **_kwargs: "")
	is_valid_frappe_branch.cache_clear()

	with pytest.raises(InvalidRemoteException) as failure:
		is_valid_frappe_branch(remote, branch)

	assert str(failure.value) == "Requested Frappe branch or tag was not found"
	assert "REMOTE_PASSWORD" not in str(failure.value)
	assert "REMOTE_TOKEN" not in str(failure.value)
	assert "BRANCH_MARKER" not in str(failure.value)
	assert failure.value.__cause__ is None
	assert failure.value.__context__ is None
	is_valid_frappe_branch.cache_clear()


def test_frappe_branch_transport_error_drops_git_error_chain(monkeypatch):
	from git.exc import GitCommandError

	remote = "https://account:REMOTE_PASSWORD@example.invalid/frappe.git"
	branch = "BRANCH_MARKER"
	git_failure = GitCommandError(
		["git", "ls-remote", remote, branch],
		128,
		stderr="TRANSPORT_MARKER\nforged-line",
	)

	def fail_remote(*_args, **_kwargs):
		raise git_failure

	monkeypatch.setattr("git.cmd.Git.ls_remote", fail_remote)
	is_valid_frappe_branch.cache_clear()

	with pytest.raises(InvalidRemoteException) as failure:
		is_valid_frappe_branch(remote, branch)

	assert str(failure.value) == "Unable to validate the Frappe Git remote"
	assert "REMOTE_PASSWORD" not in str(failure.value)
	assert "BRANCH_MARKER" not in str(failure.value)
	assert "TRANSPORT_MARKER" not in str(failure.value)
	assert failure.value.__cause__ is None
	assert failure.value.__context__ is None
	is_valid_frappe_branch.cache_clear()


def test_run_checked_redacts_console_log_and_failure(tmp_path, caplog, capsys):
	test_root = tmp_path.resolve(strict=True)
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(7)",
		"--admin-password",
		"VALUE_TO_HIDE",
	]

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	rendered = capsys.readouterr().out + caplog.text + str(failure.value)
	assert "VALUE_TO_HIDE" not in rendered
	assert "<redacted>" in rendered
	assert failure.value.returncode == 7


def test_run_checked_hides_marker_in_ambiguous_encoded_query(
	tmp_path, caplog, capsys
):
	test_root = tmp_path.resolve(strict=True)
	marker = "ENCODED_QUERY_LOG_MARKER"
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(5)",
		f"https://example.invalid/repo?view=x%26access_token%3D{marker}",
	]

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	captured = capsys.readouterr()
	rendered = (
		captured.out
		+ captured.err
		+ caplog.text
		+ str(failure.value)
		+ repr(failure.value)
	)
	assert marker not in rendered
	assert "<redacted>" in rendered
	assert failure.value.returncode == 5


def test_run_checked_hides_marker_in_malformed_url(tmp_path, caplog, capsys):
	test_root = tmp_path.resolve(strict=True)
	marker = "MALFORMED_URL_LOG_SECRET"
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(6)",
		f"https://account:{marker}@[broken/repo",
	]
	original = argv.copy()

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	captured = capsys.readouterr()
	rendered = (
		captured.out
		+ captured.err
		+ caplog.text
		+ str(failure.value)
		+ repr(failure.value)
	)
	assert marker not in rendered
	assert "<redacted>" in rendered
	assert failure.value.cmd[-1] == "<redacted>"
	assert argv == original


def test_run_checked_hides_marker_for_camel_sensitive_option(
	tmp_path, caplog, capsys
):
	test_root = tmp_path.resolve(strict=True)
	marker = "CAMEL_OPTION_LOG_SECRET"
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(7)",
		"--clientSecret",
		marker,
	]
	original = argv.copy()

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	captured = capsys.readouterr()
	rendered = (
		captured.out
		+ captured.err
		+ caplog.text
		+ str(failure.value)
		+ repr(failure.value)
	)
	assert marker not in rendered
	assert "<redacted>" in rendered
	assert failure.value.cmd[-1] == "<redacted>"
	assert argv == original


def test_run_checked_hides_marker_for_compact_sensitive_suffix(
	tmp_path, caplog, capsys
):
	test_root = tmp_path.resolve(strict=True)
	marker = "COMPACT_SUFFIX_LOG_MARKER"
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(9)",
		"--dbrootpassword",
		marker,
	]
	original = argv.copy()

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	captured = capsys.readouterr()
	rendered = (
		captured.out
		+ captured.err
		+ caplog.text
		+ str(failure.value)
		+ repr(failure.value)
	)
	assert marker not in rendered
	assert "<redacted>" in rendered
	assert failure.value.cmd[-1] == "<redacted>"
	assert argv == original


def test_run_checked_hides_marker_in_prefixed_url(tmp_path, caplog, capsys):
	test_root = tmp_path.resolve(strict=True)
	marker = "PREFIXED_URL_LOG_MARKER"
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(10)",
		f"\u200bhttps://account:{marker}@example.invalid/repo?token={marker}",
	]
	original = argv.copy()

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	captured = capsys.readouterr()
	rendered = (
		captured.out
		+ captured.err
		+ caplog.text
		+ str(failure.value)
		+ repr(failure.value)
	)
	assert marker not in rendered
	assert "<redacted>" in rendered
	assert failure.value.cmd[-1] == "<redacted>"
	assert argv == original


def test_run_checked_hides_marker_in_encoded_semicolon_query(
	tmp_path, caplog, capsys
):
	test_root = tmp_path.resolve(strict=True)
	marker = "SEMICOLON_QUERY_LOG_SECRET"
	argv = [
		sys.executable,
		"-c",
		"raise SystemExit(8)",
		f"https://example.invalid/repo?view=summary%3Btoken={marker}",
	]
	original = argv.copy()

	with (
		caplog.at_level(logging.DEBUG, logger=PROJECT_NAME),
		pytest.raises(ProcessExecutionError) as failure,
	):
		run_checked(argv, cwd=test_root, capture_output=True, display=True)

	captured = capsys.readouterr()
	rendered = (
		captured.out
		+ captured.err
		+ caplog.text
		+ str(failure.value)
		+ repr(failure.value)
	)
	assert marker not in rendered
	assert "<redacted>" in rendered
	assert failure.value.cmd[-1] == "https://example.invalid/repo?<redacted>"
	assert argv == original


def test_exec_cmd_compat_accepts_argv_and_preserves_env_mapping(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	variable = "BENCH_TEST_EXEC_CMD_ENV"
	monkeypatch.setenv(variable, "parent-value")
	overrides = {variable: "caller-value"}
	original = overrides.copy()

	return_code = exec_cmd(
		[
			sys.executable,
			"-c",
			f"import os, sys; sys.exit(os.environ[{variable!r}] != 'caller-value')",
		],
		cwd=test_root,
		env=overrides,
	)

	assert return_code == 0
	assert overrides == original


def test_get_cmd_output_compat_accepts_argv_and_checks_status(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	assert (
		get_cmd_output(
			[sys.executable, "-c", "print('captured-value')"], cwd=test_root
		)
		== "captured-value"
	)

	with pytest.raises(subprocess.CalledProcessError) as failure:
		get_cmd_output(
			[
				sys.executable,
				"-c",
				"raise SystemExit(9)",
				"--api-token",
				"VALUE_TO_HIDE",
			],
			cwd=test_root,
		)

	assert failure.value.returncode == 9
	assert "VALUE_TO_HIDE" not in str(failure.value)


def test_exec_cmd_compat_raises_exact_safe_error(tmp_path):
	test_root = tmp_path.resolve(strict=True)

	with pytest.raises(CommandFailedError) as failure:
		exec_cmd(
			[
				sys.executable,
				"-c",
				"raise SystemExit(8)",
				"--password",
				"VALUE_TO_HIDE",
			],
			cwd=test_root,
		)

	assert type(failure.value) is CommandFailedError
	assert "VALUE_TO_HIDE" not in str(failure.value)
	assert "VALUE_TO_HIDE" not in repr(failure.value.__cause__)


@pytest.mark.parametrize("invalid_argv", ["tool --version", b"tool", []])
def test_run_process_rejects_non_argv_inputs(invalid_argv):
	with pytest.raises((TypeError, ValueError)):
		run_process(invalid_argv)


def test_run_process_can_return_an_unchecked_status(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	result = run_process(
		[sys.executable, "-c", "raise SystemExit(6)"],
		cwd=test_root,
		check=False,
	)

	assert result.returncode == 6


def test_get_cmd_output_compat_handles_string_and_stderr_merge(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	command = shlex.join(
		[
			sys.executable,
			"-c",
			"import sys; print('stdout-value'); print('stderr-value', file=sys.stderr)",
		]
	)

	output = get_cmd_output(f"{command} 2>&1", cwd=test_root)

	assert output.splitlines() == ["stderr-value", "stdout-value"] or set(
		output.splitlines()
	) == {"stdout-value", "stderr-value"}


def test_get_cmd_output_string_compat_preserves_pipeline():
	assert get_cmd_output("printf x | tr x y") == "y"


def test_get_cmd_output_compat_can_explicitly_return_failed_stdout(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	output = get_cmd_output(
		[sys.executable, "-c", "print('partial-value'); raise SystemExit(5)"],
		cwd=test_root,
		_raise=False,
	)

	assert output == "partial-value"


def test_run_playbook_success_preserves_implicit_none_return(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	package_root = test_root / "bench-package"
	playbooks = package_root / "playbooks"
	bin_dir = test_root / "bin"
	playbooks.mkdir(parents=True)
	bin_dir.mkdir()
	assert package_root.resolve().is_relative_to(test_root)
	assert bin_dir.resolve().is_relative_to(test_root)

	for executable_name in ("ansible", "ansible-playbook"):
		executable = bin_dir / executable_name
		executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
		executable.chmod(0o700)
		assert executable.resolve().is_relative_to(test_root)

	monkeypatch.setattr(bench, "__path__", [str(package_root)])
	monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

	assert run_playbook("site.yml") is None


def test_run_playbook_failure_redacts_sensitive_extra_vars(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	package_root = test_root / "bench-package"
	playbooks = package_root / "playbooks"
	bin_dir = test_root / "bin"
	playbooks.mkdir(parents=True)
	bin_dir.mkdir()
	assert package_root.resolve().is_relative_to(test_root)
	assert bin_dir.resolve().is_relative_to(test_root)

	for executable_name in ("ansible", "ansible-playbook"):
		executable = bin_dir / executable_name
		executable.write_text("#!/bin/sh\nexit 4\n", encoding="utf-8")
		executable.chmod(0o700)
		assert executable.resolve().is_relative_to(test_root)

	monkeypatch.setattr(bench, "__path__", [str(package_root)])
	monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

	with pytest.raises(subprocess.CalledProcessError) as failure:
		run_playbook(
			"site.yml", extra_vars={"admin_password": "VALUE_TO_HIDE"}
		)

	assert failure.value.returncode == 4
	assert "VALUE_TO_HIDE" not in str(failure.value)
	assert "VALUE_TO_HIDE" not in repr(failure.value.cmd)
