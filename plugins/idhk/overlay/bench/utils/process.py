"""Structured subprocess helpers.

New callers should pass an argument vector to this module instead of building a
shell command string.  Compatibility wrappers for the historic string APIs live
in :mod:`bench.utils`.
"""

import json
import logging
import os
import re
import shlex
import subprocess
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit, urlunsplit

import click

from bench import PROJECT_NAME


REDACTED = "<redacted>"
_SENSITIVE_OPTION_PARTS = {
	"credential",
	"credentials",
	"passwd",
	"password",
	"secret",
	"token",
}
_SENSITIVE_KEY_OPTIONS = {"access-key", "api-key", "private-key"}
_SENSITIVE_COMPACT_SUFFIXES = _SENSITIVE_OPTION_PARTS | {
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
}
_KNOWN_POSITIONAL_SECRETS = {
	"set-admin-password": (0,),
	"set-password": (1,),
}
_CONFIG_PAIR_COMMAND = ("config", "set-common-config")
_CONFIG_PAIR_OPTIONS = {"-c", "--config"}
_URL_SCHEME_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
logger = logging.getLogger(PROJECT_NAME)


class ProcessExecutionError(subprocess.CalledProcessError):
	"""A checked-process failure that retains only display-safe argv."""

	def __init__(self, result: subprocess.CompletedProcess[str], safe_argv: list[str]):
		super().__init__(
			result.returncode,
			safe_argv,
			output=result.stdout,
			stderr=result.stderr,
		)
		self.args = (result.returncode, safe_argv)


def _is_sensitive_name(name: str) -> bool:
	normalized = name.lstrip("-").replace("_", "-")
	normalized = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", normalized)
	normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", normalized).casefold()
	parts = set(filter(None, normalized.split("-")))
	compact = normalized.replace("-", "")
	return (
		bool(parts & _SENSITIVE_OPTION_PARTS)
		or any(key_option in normalized for key_option in _SENSITIVE_KEY_OPTIONS)
		or any(compact.endswith(suffix) for suffix in _SENSITIVE_COMPACT_SUFFIXES)
	)


def _redact_query_like(value: str) -> str:
	if not value:
		return value
	decoded = unquote_plus(value)
	if ";" in value or ";" in decoded:
		return REDACTED
	if "=" not in value:
		return REDACTED if "=" in decoded else value
	if (
		decoded.count("&") != value.count("&")
		or decoded.count("=") != value.count("=")
	):
		return REDACTED

	redacted_parts = []
	for part in value.split("&"):
		if "=" not in part:
			return REDACTED
		key, part_value = part.split("=", 1)
		if not key:
			return REDACTED
		if _is_sensitive_name(unquote_plus(key)):
			part_value = REDACTED
		redacted_parts.append(f"{key}={part_value}")
	return "&".join(redacted_parts)


def _redact_url(value: str) -> str:
	prefix_length = 0
	for character in value:
		if not character.isspace() and unicodedata.category(character)[0] != "C":
			break
		prefix_length += 1
	if prefix_length and _URL_SCHEME_PREFIX.match(value[prefix_length:]):
		return REDACTED
	if not _URL_SCHEME_PREFIX.match(value):
		return value
	try:
		parts = urlsplit(value)
		hostname = parts.hostname
	except ValueError:
		return REDACTED
	if not parts.scheme or not parts.netloc or not hostname:
		return REDACTED

	netloc = parts.netloc
	if "@" in netloc:
		_netloc_userinfo, host = netloc.rsplit("@", 1)
		netloc = f"{REDACTED}@{host}"

	return urlunsplit(
		(
			parts.scheme,
			netloc,
			parts.path,
			_redact_query_like(parts.query),
			_redact_query_like(parts.fragment),
		)
	)


def _redact_json(value: str) -> str:
	try:
		parsed = json.loads(value)
	except (TypeError, ValueError):
		return _redact_url(value)

	def redact(item):
		if isinstance(item, dict):
			return {
				key: REDACTED if _is_sensitive_name(str(key)) else redact(nested)
				for key, nested in item.items()
			}
		if isinstance(item, list):
			return [redact(nested) for nested in item]
		if isinstance(item, str):
			return _redact_url(item)
		return item

	return json.dumps(redact(parsed), sort_keys=True)


def _escape_control_characters(value: str) -> str:
	def escape(character: str) -> str:
		if unicodedata.category(character)[0] != "C":
			return character
		codepoint = ord(character)
		if character == "\n":
			return r"\n"
		if character == "\r":
			return r"\r"
		if character == "\t":
			return r"\t"
		if codepoint <= 0xFF:
			return f"\\x{codepoint:02x}"
		if codepoint <= 0xFFFF:
			return f"\\u{codepoint:04x}"
		return f"\\U{codepoint:08x}"

	return "".join(escape(character) for character in value)


def _redact_config_pairs(original: list[str], redacted: list[str]) -> None:
	for command_index in range(len(original) - 1):
		if tuple(original[command_index : command_index + 2]) != _CONFIG_PAIR_COMMAND:
			continue
		index = command_index + 2
		while index < len(original):
			if original[index] in _CONFIG_PAIR_OPTIONS and index + 2 < len(original):
				if _is_sensitive_name(original[index + 1]):
					redacted[index + 2] = REDACTED
				index += 3
			else:
				index += 1
		return


def redact_argv(argv: Sequence[str]) -> list[str]:
	"""Return a display-only copy with unambiguous sensitive values hidden.

	Dynamic commands, ambiguous short flags, and other positional arguments need
	parsed Click metadata at the CLI boundary; this generic helper intentionally
	redacts only the known positional password commands below.
	"""
	redacted = _argv_copy(argv)
	original = redacted.copy()
	index = 0
	while index < len(redacted):
		token = redacted[index]
		if token.startswith("--") and "=" in token:
			option, value = token.split("=", 1)
			if _is_sensitive_name(option):
				redacted[index] = f"{option}={REDACTED}"
			else:
				redacted[index] = f"{option}={_redact_json(value)}"
		elif token.startswith("--") and _is_sensitive_name(token):
			if index + 1 < len(redacted):
				redacted[index + 1] = REDACTED
				index += 1
		elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
			name, value = token.split("=", 1)
			redacted[index] = (
				f"{name}={REDACTED}"
				if _is_sensitive_name(name)
				else f"{name}={_redact_url(value)}"
			)
		else:
			redacted[index] = _redact_json(token)
		index += 1

	for command_index, token in enumerate(original):
		command = token.replace("_", "-").casefold()
		for offset in _KNOWN_POSITIONAL_SECRETS.get(command, ()):
			secret_index = command_index + offset + 1
			if secret_index < len(redacted):
				redacted[secret_index] = REDACTED

	_redact_config_pairs(original, redacted)

	return [_escape_control_characters(token) for token in redacted]


def format_argv(argv: Sequence[str]) -> str:
	"""Format a redacted argv copy for human-readable output."""
	return shlex.join(redact_argv(argv))


def format_safe_exception(exception: BaseException) -> str:
	"""Return safe diagnostic text without rendering exception-controlled text."""
	if not isinstance(exception, BaseException):
		raise TypeError("exception must derive from BaseException")
	exception_type = _escape_control_characters(type(exception).__name__)
	if not isinstance(exception, subprocess.CalledProcessError):
		return exception_type

	details = []
	if type(exception.returncode) is int:
		details.append(f"exit status {exception.returncode}")
	if isinstance(exception.cmd, Sequence) and not isinstance(
		exception.cmd, (str, bytes)
	):
		try:
			safe_argv = redact_argv(exception.cmd)
		except (TypeError, ValueError):
			pass
		else:
			details.append(f"argv={safe_argv!r}")
	return f"{exception_type} ({'; '.join(details)})" if details else exception_type


def _argv_copy(argv: Sequence[str]) -> list[str]:
	if isinstance(argv, (str, bytes)):
		raise TypeError("argv must be a sequence of strings, not a command string")

	result = list(argv)
	if not result:
		raise ValueError("argv must not be empty")
	if not all(isinstance(argument, str) for argument in result):
		raise TypeError("argv must contain only strings")
	return result


def run_process(
	argv: Sequence[str],
	*,
	cwd: str | os.PathLike[str] | None = None,
	env: Mapping[str, str] | None = None,
	capture_output: bool = False,
	check: bool = True,
	display: bool = False,
	merge_stderr: bool = False,
) -> subprocess.CompletedProcess[str]:
	"""Run one process without a shell and return its completed result."""
	process_argv = _argv_copy(argv)
	safe_argv = redact_argv(process_argv)
	child_env = os.environ.copy()
	if env is not None:
		child_env.update(dict(env))

	if display:
		click.secho(f"$ {shlex.join(safe_argv)}", fg="bright_black")
	safe_cwd = _escape_control_characters(os.fspath(cwd)) if cwd is not None else None
	logger.debug("cwd=%r argv=%r", safe_cwd, safe_argv)

	output_options = {}
	if capture_output:
		output_options = {
			"stdout": subprocess.PIPE,
			"stderr": subprocess.STDOUT if merge_stderr else subprocess.PIPE,
		}

	result = subprocess.run(
		process_argv,
		cwd=Path(cwd) if cwd is not None else None,
		env=child_env,
		shell=False,
		check=False,
		text=True,
		**output_options,
	)
	if result.returncode:
		logger.warning(
			"cwd=%r argv=%r exited with status %d",
			safe_cwd,
			safe_argv,
			result.returncode,
		)
		if check:
			raise ProcessExecutionError(result, safe_argv) from None
	return result


def run_checked(
	argv: Sequence[str],
	*,
	cwd: str | os.PathLike[str] | None = None,
	env: Mapping[str, str] | None = None,
	capture_output: bool = False,
	display: bool = False,
	merge_stderr: bool = False,
) -> subprocess.CompletedProcess[str]:
	"""Run one process and raise when it exits unsuccessfully."""
	return run_process(
		argv,
		cwd=cwd,
		env=env,
		capture_output=capture_output,
		check=True,
		display=display,
		merge_stderr=merge_stderr,
	)
