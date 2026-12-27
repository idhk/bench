from dataclasses import FrozenInstanceError

import pytest

from bench.utils import is_git_url
from bench.utils.git import GitRemote, GitUrl, GitUrlParseError, parse_git_url


def test_parse_https_git_url():
	original = "https://github.com/frappe/frappe.git"

	assert parse_git_url(original) == GitUrl(
		original=original,
		form="uri",
		remote=GitRemote(
			scheme="https",
			user=None,
			host="github.com",
			port=None,
		),
		namespace=("frappe",),
		repository="frappe",
	)


def test_parse_scp_like_git_url():
	original = "git@github.com:frappe/frappe.git"

	assert parse_git_url(original) == GitUrl(
		original=original,
		form="scp",
		remote=GitRemote(
			scheme="ssh",
			user="git",
			host="github.com",
			port=None,
		),
		namespace=("frappe",),
		repository="frappe",
	)


def test_parse_ssh_uri_with_port():
	original = "ssh://git@example.com:2222/org/repo.git"

	assert parse_git_url(original) == GitUrl(
		original=original,
		form="uri",
		remote=GitRemote(
			scheme="ssh",
			user="git",
			host="example.com",
			port=2222,
		),
		namespace=("org",),
		repository="repo",
	)


def test_parse_legacy_scp_port_form():
	"""A numeric token before a second colon is Bench's legacy SSH port."""
	original = "git@github.com:22:frappe/frappe"

	parsed = parse_git_url(original)

	assert parsed.form == "scp"
	assert parsed.remote == GitRemote(
		scheme="ssh",
		user="git",
		host="github.com",
		port=22,
	)
	assert parsed.namespace == ("frappe",)
	assert parsed.repository == "frappe"


def test_query_is_rejected_without_echoing_its_secret():
	secret = "query-secret-value"
	url = f"https://github.com/org/repo.git?access_token={secret}"

	with pytest.raises(GitUrlParseError) as error:
		parse_git_url(url)

	assert secret not in str(error.value)


def test_authenticated_url_has_a_secret_free_repr_and_display():
	password = "transport-password"
	url = f"https://oauth-user:{password}@github.com/org/repo.git"

	parsed = parse_git_url(url)

	assert parsed.original == url
	assert parsed.remote.user == "oauth-user"
	assert "oauth-user" not in repr(parsed)
	assert "oauth-user" not in repr(parsed.remote)
	assert password not in repr(parsed)
	assert password not in repr(parsed.remote)
	assert parsed.safe_display() == "https://github.com/org/repo"
	assert str(parsed) == parsed.safe_display()


@pytest.mark.parametrize(
	(
		"url",
		"form",
		"scheme",
		"user",
		"host",
		"port",
		"namespace",
		"repository",
	),
	[
		(
			"ssh://git@[2001:db8::1]:2222/org/repo.git",
			"uri",
			"ssh",
			"git",
			"2001:db8::1",
			2222,
			("org",),
			"repo",
		),
		(
			"https://git.example.com/org/repo.name.git",
			"uri",
			"https",
			None,
			"git.example.com",
			None,
			("org",),
			"repo.name",
		),
		(
			"deploy-user@git.example.com:team/repository.git",
			"scp",
			"ssh",
			"deploy-user",
			"git.example.com",
			None,
			("team",),
			"repository",
		),
		(
			"https://gitlab.example.com/group/subgroup/repository.git",
			"uri",
			"https",
			None,
			"gitlab.example.com",
			None,
			("group", "subgroup"),
			"repository",
		),
		(
			"git://github.com/org/repository.git",
			"uri",
			"git",
			None,
			"github.com",
			None,
			("org",),
			"repository",
		),
		(
			"http://github.com/org/repository.git",
			"uri",
			"http",
			None,
			"github.com",
			None,
			("org",),
			"repository",
		),
	],
)
def test_supported_git_url_metadata(
	url,
	form,
	scheme,
	user,
	host,
	port,
	namespace,
	repository,
):
	parsed = parse_git_url(url)

	assert parsed.form == form
	assert parsed.remote == GitRemote(
		scheme=scheme,
		user=user,
		host=host,
		port=port,
	)
	assert parsed.namespace == namespace
	assert parsed.repository == repository


@pytest.mark.parametrize(
	"value",
	[
		"https://github.com/org/repo.git#main",
		"https://github.com/org/repo.git#",
		"https://github.com/org/repo.git?",
		"https://github.com/org/repo.git/",
		"https://github.com/org/re%70o.git",
		"https://github.com/org/../repo.git",
		"https://github.com/org/repo name.git",
		"frappe/frappe",
		"/tmp/repository.git",
		r"C:\work\repository.git",
		"C:/work/repository.git",
		"file:///tmp/repository.git",
	],
)
def test_ambiguous_or_local_git_url_forms_are_rejected(value):
	with pytest.raises(GitUrlParseError):
		parse_git_url(value)


@pytest.mark.parametrize(
	"value",
	[
		"ssh://git@example.com:not-a-port/org/repo.git",
		"ssh://git@example.com:70000/org/repo.git",
		"git@github.com:70000:org/repo.git",
	],
)
def test_invalid_ports_raise_the_dedicated_parse_error(value):
	with pytest.raises(GitUrlParseError):
		parse_git_url(value)


def test_is_git_url_uses_the_structured_parser_policy():
	assert is_git_url("https://github.com/org/repo.git")
	assert is_git_url("git@github.com:22:org/repo.git")
	assert not is_git_url("https://github.com/org/repo.git?token=secret")
	assert not is_git_url("ssh://git@example.com:not-a-port/org/repo.git")
	assert not is_git_url("file:///tmp/repo.git")


def test_is_git_url_does_not_swallow_type_errors():
	with pytest.raises(TypeError):
		is_git_url(None)


@pytest.mark.parametrize(
	("leaf", "repository"),
	[
		("repo.name", "repo.name"),
		("repo.GIT", "repo.GIT"),
		("repo.git.backup", "repo.git.backup"),
		("repo.git.git", "repo.git"),
	],
)
def test_only_a_terminal_lowercase_dot_git_suffix_is_removed(leaf, repository):
	parsed = parse_git_url(f"https://github.com/org/{leaf}")

	assert parsed.repository == repository


def test_git_url_value_objects_are_frozen():
	parsed = parse_git_url("ssh://git@example.com/org/repo.git")

	with pytest.raises(FrozenInstanceError):
		parsed.repository = "replacement"
	with pytest.raises(FrozenInstanceError):
		parsed.remote.port = 22


def test_ipv6_safe_display_restores_brackets_without_userinfo():
	parsed = parse_git_url("ssh://git@[2001:db8::1]:2222/org/repo.git")

	assert parsed.safe_display() == "ssh://[2001:db8::1]:2222/org/repo"


@pytest.mark.parametrize(
	"value",
	[
		"\nhttps://HOST_MARKER.example/org/repo.git",
		"\thttps://HOST_MARKER.example/org/repo.git",
		"https://HOST MARKER.example/org/repo.git",
		"https://account:SECRET\\@HOST_MARKER.example/org/repo.git",
		"https://account@trusted.example@HOST_MARKER.example/org/repo.git",
		"https://HOST_MARKER.example\\evil.example/org/repo.git",
	],
)
def test_git_url_rejects_unsafe_original_and_ambiguous_authority(value):
	with pytest.raises(GitUrlParseError) as failure:
		parse_git_url(value)

	assert "HOST_MARKER" not in str(failure.value)
	assert "SECRET" not in str(failure.value)
	assert "\n" not in str(failure.value)
	assert "\t" not in str(failure.value)
