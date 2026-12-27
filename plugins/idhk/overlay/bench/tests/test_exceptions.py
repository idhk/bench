import pytest

from bench.exceptions import (
	DependencyAuthenticationError,
	DependencyCycleError,
	DependencyHTTPError,
	DependencyParseError,
	DependencyResolutionError,
	DependencyTransportError,
)


def test_dependency_error_taxonomy_retains_only_typed_safe_context():
	cycle_path = (
		"root-app",
		"https://account:CYCLE_PATH_MARKER@example.invalid/private-repo",
		"root-app",
	)
	transport_error = DependencyTransportError()
	authentication_error = DependencyAuthenticationError(401)
	http_error = DependencyHTTPError(404)
	parse_error = DependencyParseError()
	cycle_error = DependencyCycleError(cycle_path)
	errors = [
		transport_error,
		authentication_error,
		http_error,
		parse_error,
		cycle_error,
	]

	assert all(isinstance(error, DependencyResolutionError) for error in errors)
	assert isinstance(authentication_error, DependencyHTTPError)
	assert type(transport_error) is DependencyTransportError
	assert type(http_error) is DependencyHTTPError
	assert type(parse_error) is DependencyParseError
	assert type(cycle_error) is DependencyCycleError
	assert authentication_error.status_code == 401
	assert http_error.status_code == 404
	assert cycle_error.path == cycle_path

	unsafe_context = {
		"url": "https://account:URL_MARKER@example.invalid/private-repo",
		"response_body": '{"token":"BODY_MARKER"}',
		"secret": "SECRET_MARKER",
	}
	for error in errors:
		for name, value in unsafe_context.items():
			setattr(error, name, value)
		rendered = f"{str(error)} {repr(error)}"
		assert error.args == (str(error),)
		assert "example.invalid" not in rendered
		assert "CYCLE_PATH_MARKER" not in rendered
		assert "BODY_MARKER" not in rendered
		assert "SECRET_MARKER" not in rendered


@pytest.mark.parametrize(
	("error_type", "status_code"),
	[
		(DependencyAuthenticationError, 401),
		(DependencyAuthenticationError, 403),
		(DependencyHTTPError, 100),
		(DependencyHTTPError, 404),
		(DependencyHTTPError, 500),
		(DependencyHTTPError, 599),
	],
)
def test_dependency_http_errors_retain_valid_status(error_type, status_code):
	error = error_type(status_code)

	assert type(error) is error_type
	assert error.status_code == status_code


@pytest.mark.parametrize(
	"error_type", [DependencyTransportError, DependencyParseError]
)
def test_detail_free_dependency_errors_reject_unsafe_positional_context(error_type):
	with pytest.raises(TypeError):
		error_type("https://account:UNSAFE_MARKER@example.invalid/private-repo")


@pytest.mark.parametrize(
	("error_type", "status_code", "expected_error"),
	[
		(DependencyHTTPError, 401, ValueError),
		(DependencyHTTPError, 403, ValueError),
		(DependencyAuthenticationError, 400, ValueError),
		(DependencyAuthenticationError, 404, ValueError),
		(DependencyHTTPError, True, TypeError),
		(DependencyHTTPError, "404", TypeError),
		(DependencyHTTPError, 99, ValueError),
		(DependencyHTTPError, 600, ValueError),
	],
)
def test_dependency_http_errors_reject_misclassified_or_invalid_status(
	error_type, status_code, expected_error
):
	with pytest.raises(expected_error):
		error_type(status_code)


def test_dependency_cycle_error_retains_an_immutable_path_snapshot():
	path = ["root-app", "dependency-app", "root-app"]
	error = DependencyCycleError(path)
	path[1] = "changed-after-construction"

	assert error.path == ("root-app", "dependency-app", "root-app")
	assert error.args == ("dependency cycle detected",)


@pytest.mark.parametrize(
	("path", "expected_error"),
	[("root-app", TypeError), ([], ValueError), (["root-app", 7], TypeError)],
)
def test_dependency_cycle_error_rejects_invalid_paths(path, expected_error):
	with pytest.raises(expected_error):
		DependencyCycleError(path)
