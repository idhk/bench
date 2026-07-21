from collections.abc import Sequence


class InvalidBranchException(Exception):
	pass


class InvalidRemoteException(Exception):
	pass


class PatchError(Exception):
	pass


class CommandFailedError(Exception):
	pass


class BenchNotFoundError(Exception):
	pass


class ValidationError(Exception):
	pass


class AppNotInstalledError(ValidationError):
	pass


class CannotUpdateReleaseBench(ValidationError):
	pass


class FeatureDoesNotExistError(CommandFailedError):
	pass

class VersionNotFound(Exception):
	pass

class AppInstallationError(CommandFailedError):
    pass


class DependencyResolutionError(Exception):
	"""Base class for safe, typed dependency-resolution failures."""

	_safe_message = "dependency resolution failed"

	def __init__(self):
		super().__init__(self._safe_message)


class DependencyTransportError(DependencyResolutionError):
	"""Raised when dependency metadata cannot be transported."""

	_safe_message = "dependency transport failed"


class DependencyHTTPError(DependencyResolutionError):
	"""Raised for a non-authentication HTTP failure."""

	_safe_message = "dependency request returned an HTTP error"
	_AUTHENTICATION_STATUSES = {401, 403}

	@staticmethod
	def _validated_status_code(status_code: int) -> int:
		if isinstance(status_code, bool) or not isinstance(status_code, int):
			raise TypeError("status_code must be an integer")
		if not 100 <= status_code <= 599:
			raise ValueError("status_code must be between 100 and 599")
		return status_code

	def __init__(self, status_code: int):
		status_code = self._validated_status_code(status_code)
		if status_code in self._AUTHENTICATION_STATUSES:
			raise ValueError(
				"401 and 403 must use DependencyAuthenticationError"
			)
		self.status_code = status_code
		super().__init__()


class DependencyAuthenticationError(DependencyHTTPError):
	"""Raised for dependency HTTP authentication or authorization failure."""

	_safe_message = "dependency authentication failed"

	def __init__(self, status_code: int):
		status_code = self._validated_status_code(status_code)
		if status_code not in self._AUTHENTICATION_STATUSES:
			raise ValueError("authentication status_code must be 401 or 403")
		self.status_code = status_code
		DependencyResolutionError.__init__(self)


class DependencyParseError(DependencyResolutionError):
	"""Raised when dependency metadata cannot be parsed."""

	_safe_message = "dependency metadata parsing failed"


class DependencyCycleError(DependencyResolutionError):
	"""Raised when dependency traversal finds a cycle."""

	_safe_message = "dependency cycle detected"

	def __init__(self, path: Sequence[str]):
		if isinstance(path, (str, bytes)) or not isinstance(path, Sequence):
			raise TypeError("path must be a sequence of strings")
		if not path:
			raise ValueError("path must not be empty")
		if not all(isinstance(component, str) for component in path):
			raise TypeError("path must contain only strings")
		self.path = tuple(path)
		super().__init__()
