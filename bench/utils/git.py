"""Structured Git URL identities."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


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
