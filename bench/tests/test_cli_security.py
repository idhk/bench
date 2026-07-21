import logging
import subprocess
import sys

import pytest

import bench.cli as cli_module
from bench import PROJECT_NAME
from bench.exceptions import CommandFailedError
from bench.utils import setup_logging
from bench.utils.process import ProcessExecutionError, redact_argv


PRIVATE_MARKER = "cli-private-marker"
CAUSE_MARKER = "cli-cause-marker"


class PayloadError(RuntimeError):
	def __str__(self):
		return PRIVATE_MARKER

	def __repr__(self):
		return PRIVATE_MARKER


class _SafeHelpContext:
	def __init__(self, *args, **kwargs):
		pass

	def get_help(self):
		return "safe help"


def _clear_added_handlers(logger, original_handlers):
	for handler in list(logger.handlers):
		if handler not in original_handlers:
			logger.removeHandler(handler)
			handler.close()


@pytest.mark.parametrize(
	"sensitive_argv",
	[
		["--password", PRIVATE_MARKER],
		[f"--password={PRIVATE_MARKER}"],
		["--db-root-password", PRIVATE_MARKER],
		[f"--admin-password={PRIVATE_MARKER}"],
		[
			f"https://user:{PRIVATE_MARKER}@example.invalid/org/repo.git"
			f"?access_token={PRIVATE_MARKER}#client_secret={PRIVATE_MARKER}"
		],
		["config", "set-common-config", "-c", "db_password", PRIVATE_MARKER],
	],
)
def test_cli_persists_only_tokenized_redacted_argv(
	tmp_path, monkeypatch, capsys, sensitive_argv
):
	logs = tmp_path / "logs"
	logs.mkdir()
	argv = [
		"bench",
		"--help",
		*sensitive_argv,
		"-p",
		"Procfile.dev",
		"display\nforged-entry",
	]
	original_argv = argv.copy()
	logger = logging.getLogger(PROJECT_NAME)
	original_handlers = list(logger.handlers)
	original_propagate = logger.propagate

	monkeypatch.setattr(sys, "argv", argv)
	monkeypatch.setenv("CI", "1")
	monkeypatch.setattr(cli_module, "setup_clear_cache", lambda: None)
	monkeypatch.setattr(cli_module, "change_working_directory", lambda: None)
	monkeypatch.setattr(cli_module, "get_cmd_from_sysargv", lambda: None)
	monkeypatch.setattr(cli_module, "get_config", lambda path: {})
	monkeypatch.setattr(cli_module, "check_uid", lambda: None)
	monkeypatch.setattr(cli_module, "change_uid", lambda: None)
	monkeypatch.setattr(cli_module, "change_dir", lambda: None)
	monkeypatch.setattr(cli_module, "is_bench_directory", lambda: False)
	monkeypatch.setattr(cli_module, "log", lambda *args, **kwargs: None)
	monkeypatch.setattr(cli_module.click, "Context", _SafeHelpContext)
	monkeypatch.setattr(cli_module, "setup_logging", lambda: setup_logging(tmp_path))

	try:
		cli_module.cli()
		for handler in logger.handlers:
			handler.flush()
		persisted = (logs / "bench.log").read_text()
	finally:
		_clear_added_handlers(logger, original_handlers)
		logger.propagate = original_propagate

	assert sys.argv == original_argv
	assert PRIVATE_MARKER not in persisted
	assert "<redacted>" in persisted
	assert "Procfile.dev" in persisted
	assert "'display\\\\nforged-entry'" in persisted
	assert "display\nforged-entry" not in persisted
	assert "safe help" in capsys.readouterr().out


def test_execute_cmd_redacts_terminal_and_warning_without_rendering_exception(
	tmp_path, capsys
):
	log_path = tmp_path / "bench.log"
	logger = logging.getLogger(f"{PROJECT_NAME}.test.cli-security")
	logger.handlers.clear()
	logger.propagate = False
	logger.setLevel(logging.DEBUG)
	handler = logging.FileHandler(log_path)
	logger.addHandler(handler)
	argv = [
		"bench",
		"new-site",
		"example.invalid",
		"--password",
		PRIVATE_MARKER,
		f"--admin-password={PRIVATE_MARKER}",
		"--db-root-password",
		PRIVATE_MARKER,
		f"https://user:{PRIVATE_MARKER}@example.invalid/repo"
		f"?token={PRIVATE_MARKER}#client_secret={PRIVATE_MARKER}",
		"config",
		"set-common-config",
		"-c",
		"db_password",
		PRIVATE_MARKER,
		"-p",
		"Procfile.dev",
		"display\nforged-entry",
	]

	try:
		with pytest.raises(PayloadError):
			with cli_module.execute_cmd(
				check_for_update=False, command=argv, logger=logger
			):
				raise PayloadError(PRIVATE_MARKER) from ValueError(CAUSE_MARKER)
	finally:
		handler.flush()
		logger.removeHandler(handler)
		handler.close()

	terminal = capsys.readouterr()
	visible = terminal.out + terminal.err + log_path.read_text()
	assert PRIVATE_MARKER not in visible
	assert CAUSE_MARKER not in visible
	assert "PayloadError" in visible
	assert "<redacted>" in visible
	assert "Procfile.dev" in visible
	assert "display\nforged-entry" not in visible


def test_execute_cmd_never_logs_textual_system_exit_code(tmp_path, capsys):
	log_path = tmp_path / "bench.log"
	logger = logging.getLogger(f"{PROJECT_NAME}.test.cli-system-exit")
	logger.handlers.clear()
	logger.propagate = False
	logger.setLevel(logging.DEBUG)
	handler = logging.FileHandler(log_path)
	logger.addHandler(handler)

	try:
		with pytest.raises(SystemExit):
			with cli_module.execute_cmd(
				check_for_update=False,
				command=["bench", "unknown-command"],
				logger=logger,
			):
				raise SystemExit(PRIVATE_MARKER)
	finally:
		handler.flush()
		logger.removeHandler(handler)
		handler.close()

	terminal = capsys.readouterr()
	visible = terminal.out + terminal.err + log_path.read_text()
	assert PRIVATE_MARKER not in visible
	assert "status 1" in visible


@pytest.mark.parametrize("error_kind", ["unknown", "command-failed"])
def test_exception_handler_never_renders_payload_cause_or_context(
	capsys, error_kind
):
	previous_hook = sys.excepthook
	try:
		try:
			if error_kind == "command-failed":
				raise subprocess.CalledProcessError(
					9, ["tool", "--password", CAUSE_MARKER]
				)
			raise ValueError(CAUSE_MARKER)
		except Exception as cause:
			try:
				if error_kind == "command-failed":
					raise CommandFailedError(PRIVATE_MARKER) from cause
				raise PayloadError(PRIVATE_MARKER) from cause
			except Exception as error:
				exception = error
				tb = error.__traceback__

		cli_module.setup_exception_handler()
		hook = sys.excepthook
	finally:
		sys.excepthook = previous_hook

	hook(type(exception), exception, tb)
	terminal = capsys.readouterr()
	visible = terminal.out + terminal.err
	assert PRIVATE_MARKER not in visible
	assert CAUSE_MARKER not in visible
	assert type(exception).__name__ in visible


def test_exception_handler_shows_only_safe_process_status_and_argv(capsys):
	argv = ["tool", "--password", PRIVATE_MARKER]
	result = subprocess.CompletedProcess(argv, 23)
	error = ProcessExecutionError(result, redact_argv(argv))
	previous_hook = sys.excepthook
	try:
		cli_module.setup_exception_handler()
		hook = sys.excepthook
	finally:
		sys.excepthook = previous_hook

	hook(type(error), error, None)
	terminal = capsys.readouterr()
	visible = terminal.out + terminal.err
	assert PRIVATE_MARKER not in visible
	assert "ProcessExecutionError" in visible
	assert "exit status 23" in visible
	assert "argv=" in visible
	assert "<redacted>" in visible
