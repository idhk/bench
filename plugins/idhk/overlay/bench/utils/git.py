"""Structured Git URL identities."""

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import SplitResult, urlsplit


_SCP_LIKE_URL = re.compile(
	r"\A(?P<user>[A-Za-z0-9._-]+)@(?P<host>[A-Za-z0-9.-]+):(?P<path>[^?#]+)\Z"
)
_URI_SCHEMES = frozenset({"git", "http", "https", "ssh"})


class GitUrlParseError(ValueError):
	"""Raised when a value is not an accepted Git remote URL."""


def _validate_port(port: int | None) -> int | None:
	if port is not None and not 1 <= port <= 65535:
		raise GitUrlParseError("Git URL port is outside the accepted range")
	return port


def _validate_original(value: str) -> None:
	if any(
		character == "\\"
		or character.isspace()
		or unicodedata.category(character)[0] == "C"
		for character in value
	):
		raise GitUrlParseError("Git URL contains unsafe characters")


def _validate_uri_authority(parts: SplitResult, host: str) -> None:
	authority = parts.netloc
	if not authority or authority.count("@") > 1:
		raise GitUrlParseError("Git URL authority is ambiguous")
	if "@" in authority:
		userinfo, host_port = authority.split("@", 1)
		if not userinfo:
			raise GitUrlParseError("Git URL authority is ambiguous")
	else:
		host_port = authority

	if host_port.startswith("["):
		closing_bracket = host_port.find("]")
		if closing_bracket < 0:
			raise GitUrlParseError("Git URL authority is invalid")
		raw_host = host_port[1:closing_bracket]
		port_suffix = host_port[closing_bracket + 1 :]
		if port_suffix and (
			not port_suffix.startswith(":") or not port_suffix[1:]
		):
			raise GitUrlParseError("Git URL authority is invalid")
	else:
		if host_port.count(":") > 1:
			raise GitUrlParseError("IPv6 Git hosts must be bracketed")
		raw_host, separator, raw_port = host_port.rpartition(":")
		if not separator:
			raw_host = host_port
		elif not raw_host or not raw_port:
			raise GitUrlParseError("Git URL authority is invalid")

	if not raw_host or raw_host.casefold() != host.casefold():
		raise GitUrlParseError("Git URL host is invalid")


def _repository_identity(path: str, *, uri_path: bool) -> tuple[tuple[str, ...], str]:
	if "%" in path:
		raise GitUrlParseError("percent-encoded Git paths are not accepted")
	if uri_path:
		if not path.startswith("/") or path.startswith("//"):
			raise GitUrlParseError("Git URL path must be absolute and unambiguous")
		path = path[1:]
	segments = tuple(path.split("/"))
	if len(segments) < 2 or any(
		not segment
		or segment in {".", ".."}
		or "\\" in segment
		or any(character.isspace() or ord(character) < 32 for character in segment)
		for segment in segments
	):
		raise GitUrlParseError("Git URL must name an unambiguous repository path")
	repository = segments[-1].removesuffix(".git")
	if not repository:
		raise GitUrlParseError("Git URL must name a repository")
	return segments[:-1], repository


@dataclass(frozen=True)
class GitRemote:
	scheme: str
	user: str | None = field(repr=False)
	host: str
	port: int | None


@dataclass(frozen=True)
class GitUrl:
	original: str = field(repr=False)
	form: str
	remote: GitRemote
	namespace: tuple[str, ...]
	repository: str

	def safe_display(self) -> str:
		"""Return normalized remote identity without any URL userinfo."""
		host = f"[{self.remote.host}]" if ":" in self.remote.host else self.remote.host
		path = "/".join((*self.namespace, self.repository))
		if self.form == "scp":
			legacy_port = f"{self.remote.port}:" if self.remote.port is not None else ""
			return f"{host}:{legacy_port}{path}"
		port = f":{self.remote.port}" if self.remote.port is not None else ""
		return f"{self.remote.scheme}://{host}{port}/{path}"

	def __str__(self) -> str:
		return self.safe_display()


def parse_git_url(value: str) -> GitUrl:
	"""Parse an accepted remote while preserving its unmodified execution URL."""
	if not isinstance(value, str):
		raise TypeError("Git URL must be a string")
	_validate_original(value)
	if "?" in value or "#" in value:
		raise GitUrlParseError("Git URL query strings and fragments are not accepted")
	scp_match = _SCP_LIKE_URL.fullmatch(value)
	if scp_match:
		scp_path = scp_match.group("path")
		port = None
		legacy_port, separator, repository_path = scp_path.partition(":")
		# Bench historically accepted user@host:PORT:namespace/repository.  A
		# numeric token followed by the second colon is unambiguously its port.
		if separator and legacy_port.isdecimal():
			port = _validate_port(int(legacy_port))
			scp_path = repository_path
		namespace, repository = _repository_identity(scp_path, uri_path=False)
		return GitUrl(
			original=value,
			form="scp",
			remote=GitRemote(
				scheme="ssh",
				user=scp_match.group("user"),
				host=scp_match.group("host"),
				port=port,
			),
			namespace=namespace,
			repository=repository,
		)
	try:
		parts = urlsplit(value)
		host = parts.hostname
		port = _validate_port(parts.port)
	except ValueError:
		raise GitUrlParseError("Git URL authority is invalid") from None
	if parts.scheme not in _URI_SCHEMES or not host:
		raise GitUrlParseError("unsupported or incomplete Git URL")
	_validate_uri_authority(parts, host)
	namespace, repository = _repository_identity(parts.path, uri_path=True)
	return GitUrl(
		original=value,
		form="uri",
		remote=GitRemote(
			scheme=parts.scheme,
			user=parts.username,
			host=host,
			port=port,
		),
		namespace=namespace,
		repository=repository,
	)
