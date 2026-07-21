import os
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from bench.utils import paths
from bench.utils.paths import (
	PathIdentityError,
	ProtectedPathError,
	SafePath,
	SymlinkPathError,
	UnsafePathError,
)


def _assert_contained(test_root, candidate, *, strict=True):
	canonical_root = test_root.resolve(strict=True)
	canonical_candidate = candidate.resolve(strict=strict)
	assert canonical_candidate.is_relative_to(canonical_root)
	return canonical_candidate


def test_root_argument_canonicalizes_equivalent_spellings(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	container = test_root / "container"
	bench_path = container / "bench"
	_assert_contained(test_root, container, strict=False)
	container.mkdir()
	_assert_contained(test_root, bench_path, strict=False)
	bench_path.mkdir()
	monkeypatch.chdir(container)

	relative = SafePath.root_argument("bench")
	absolute = SafePath.root_argument(bench_path)
	dotted = SafePath.root_argument(container / "unused" / ".." / "bench")

	assert relative.path == absolute.path == dotted.path == bench_path.resolve(strict=True)
	assert relative.identity == absolute.identity == dotted.identity


def test_safe_path_cannot_be_constructed_without_validation():
	with pytest.raises(TypeError, match="validation constructor"):
		SafePath()


def test_file_identity_is_frozen(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "bench"
	_assert_contained(test_root, target, strict=False)
	target.mkdir()
	identity = SafePath.root_argument(target).identity
	assert identity is not None

	with pytest.raises(FrozenInstanceError):
		identity.inode += 1


def test_root_argument_rejects_filesystem_root_without_mutating_it():
	filesystem_root = Path(os.path.abspath(os.sep))

	with pytest.raises(ProtectedPathError):
		SafePath.root_argument(filesystem_root)


def test_root_argument_rejects_home_via_pure_mocked_policy(tmp_path, monkeypatch):
	test_root = tmp_path.resolve(strict=True)
	mocked_home = test_root / "mock-home"
	_assert_contained(test_root, mocked_home, strict=False)
	mocked_home.mkdir()
	monkeypatch.setattr(paths, "_home_directory", lambda: mocked_home.resolve(strict=True))

	with pytest.raises(ProtectedPathError):
		SafePath.root_argument(mocked_home)


def test_root_argument_rejects_symlink_leaf_and_ancestor(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	real_parent = test_root / "real-parent"
	bench_path = real_parent / "bench"
	leaf_alias = test_root / "bench-alias"
	ancestor_alias = test_root / "parent-alias"
	_assert_contained(test_root, real_parent, strict=False)
	real_parent.mkdir()
	_assert_contained(test_root, bench_path, strict=False)
	bench_path.mkdir()
	_assert_contained(test_root, leaf_alias, strict=False)
	leaf_alias.symlink_to(bench_path, target_is_directory=True)
	_assert_contained(test_root, ancestor_alias, strict=False)
	ancestor_alias.symlink_to(real_parent, target_is_directory=True)

	with pytest.raises(SymlinkPathError):
		SafePath.root_argument(leaf_alias)
	with pytest.raises(SymlinkPathError):
		SafePath.root_argument(ancestor_alias / "bench")


def test_root_argument_rejects_symlink_component_elided_by_parent_alias(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	bench_path = test_root / "bench"
	real_parent = test_root / "real-parent"
	ancestor_alias = test_root / "parent-alias"
	_assert_contained(test_root, bench_path, strict=False)
	bench_path.mkdir()
	_assert_contained(test_root, real_parent, strict=False)
	real_parent.mkdir()
	_assert_contained(test_root, ancestor_alias, strict=False)
	ancestor_alias.symlink_to(real_parent, target_is_directory=True)

	with pytest.raises(SymlinkPathError):
		SafePath.root_argument(ancestor_alias / ".." / bench_path.name)


def test_root_argument_rejects_non_directory(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "not-a-directory"
	_assert_contained(test_root, target, strict=False)
	target.write_text("ordinary file", encoding="utf-8")

	with pytest.raises(UnsafePathError, match="directory"):
		SafePath.root_argument(target)


def test_missing_root_requires_explicit_policy_and_revalidates_absence(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	target = test_root / "future-bench"
	_assert_contained(test_root, target, strict=False)

	with pytest.raises(FileNotFoundError):
		SafePath.root_argument(target)
	validated = SafePath.root_argument(target, must_exist=False)
	assert not validated.exists

	_assert_contained(test_root, target, strict=False)
	target.mkdir()
	with pytest.raises(PathIdentityError, match="appeared"):
		validated.revalidate()


def test_root_revalidate_detects_anchor_replacement(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	container = test_root / "container"
	bench_path = container / "bench"
	moved_container = test_root / "moved-container"
	_assert_contained(test_root, container, strict=False)
	container.mkdir()
	_assert_contained(test_root, bench_path, strict=False)
	bench_path.mkdir()
	validated = SafePath.root_argument(bench_path)

	_assert_contained(test_root, container, strict=True)
	container.rename(moved_container)
	_assert_contained(test_root, container, strict=False)
	container.mkdir()

	with pytest.raises(PathIdentityError, match="anchor identity"):
		validated.revalidate()


@pytest.mark.parametrize(
	"component",
	["", ".", "..", "nested/child", r"nested\child", "bad\0name"],
)
def test_child_component_rejects_non_basename_values(tmp_path, component):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	anchor = SafePath.root_argument(anchor_path)

	with pytest.raises(UnsafePathError, match="one path component"):
		SafePath.child_component(anchor, component, must_exist=False)


def test_child_component_rejects_absolute_value(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	anchor = SafePath.root_argument(anchor_path)

	with pytest.raises(UnsafePathError, match="one path component"):
		SafePath.child_component(anchor, str(test_root / "other"), must_exist=False)


def test_unlink_leaf_removes_only_an_authorized_symlink(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	referent = test_root / "referent"
	sentinel = referent / "sentinel.txt"
	link = anchor_path / "linked-app"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	_assert_contained(test_root, referent, strict=False)
	referent.mkdir()
	_assert_contained(test_root, sentinel, strict=False)
	sentinel.write_text("preserve me", encoding="utf-8")
	_assert_contained(test_root, link, strict=False)
	link.symlink_to(referent, target_is_directory=True)
	anchor = SafePath.root_argument(anchor_path)

	with pytest.raises(SymlinkPathError):
		SafePath.child_component(anchor, link.name)
	validated = SafePath.child_component(
		anchor, link.name, allow_leaf_symlink=True
	)
	assert validated.leaf_is_symlink

	_assert_contained(test_root, link, strict=True)
	validated.unlink_leaf()

	assert not os.path.lexists(link)
	assert sentinel.read_text(encoding="utf-8") == "preserve me"


def test_remove_tree_deletes_only_revalidated_directory(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	target = anchor_path / "app"
	target_sentinel = target / "owned.txt"
	sibling_sentinel = anchor_path / "preserve.txt"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	_assert_contained(test_root, target, strict=False)
	target.mkdir()
	_assert_contained(test_root, target_sentinel, strict=False)
	target_sentinel.write_text("owned", encoding="utf-8")
	_assert_contained(test_root, sibling_sentinel, strict=False)
	sibling_sentinel.write_text("preserve", encoding="utf-8")
	validated = SafePath.child_component(SafePath.root_argument(anchor_path), target.name)

	_assert_contained(test_root, validated.path, strict=True)
	validated.remove_tree()

	assert not target.exists()
	assert sibling_sentinel.read_text(encoding="utf-8") == "preserve"


def test_unlink_leaf_rejects_replaced_identity(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	referent = test_root / "referent"
	referent_sentinel = referent / "sentinel.txt"
	link = anchor_path / "linked-app"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	_assert_contained(test_root, referent, strict=False)
	referent.mkdir()
	_assert_contained(test_root, referent_sentinel, strict=False)
	referent_sentinel.write_text("preserve me", encoding="utf-8")
	_assert_contained(test_root, link, strict=False)
	link.symlink_to(referent, target_is_directory=True)
	validated = SafePath.child_component(
		SafePath.root_argument(anchor_path),
		link.name,
		allow_leaf_symlink=True,
	)

	_assert_contained(test_root, link, strict=True)
	link.unlink()
	_assert_contained(test_root, link, strict=False)
	link.write_text("replacement", encoding="utf-8")

	with pytest.raises(PathIdentityError, match="identity changed"):
		validated.unlink_leaf()

	assert link.read_text(encoding="utf-8") == "replacement"
	assert referent_sentinel.read_text(encoding="utf-8") == "preserve me"


def test_remove_tree_rejects_replaced_identity(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	target = anchor_path / "app"
	moved_target = anchor_path / "original-app"
	original_sentinel = target / "original.txt"
	replacement_sentinel = target / "replacement.txt"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	_assert_contained(test_root, target, strict=False)
	target.mkdir()
	_assert_contained(test_root, original_sentinel, strict=False)
	original_sentinel.write_text("original", encoding="utf-8")
	validated = SafePath.child_component(SafePath.root_argument(anchor_path), target.name)

	_assert_contained(test_root, target, strict=True)
	target.rename(moved_target)
	_assert_contained(test_root, target, strict=False)
	target.mkdir()
	_assert_contained(test_root, replacement_sentinel, strict=False)
	replacement_sentinel.write_text("replacement", encoding="utf-8")

	with pytest.raises(PathIdentityError, match="identity changed"):
		validated.remove_tree()

	assert (moved_target / original_sentinel.name).read_text(encoding="utf-8") == "original"
	assert replacement_sentinel.read_text(encoding="utf-8") == "replacement"


def test_remove_tree_rejects_a_regular_file(tmp_path):
	test_root = tmp_path.resolve(strict=True)
	anchor_path = test_root / "anchor"
	target = anchor_path / "app.txt"
	_assert_contained(test_root, anchor_path, strict=False)
	anchor_path.mkdir()
	_assert_contained(test_root, target, strict=False)
	target.write_text("preserve me", encoding="utf-8")
	validated = SafePath.child_component(SafePath.root_argument(anchor_path), target.name)

	with pytest.raises(UnsafePathError, match="directory"):
		validated.remove_tree()

	assert target.read_text(encoding="utf-8") == "preserve me"
