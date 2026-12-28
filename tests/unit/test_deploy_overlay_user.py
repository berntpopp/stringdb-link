"""Deploy contract guard: the fleet controller's runtime observer proves the
effective container uid from /proc, so the deployed NPM overlay must declare a
numeric non-root `user` for every service; the release Compose files feed the
shared release gate (`container_release.py validate-compose`), which forbids
`user` there entirely."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]  # tests/unit/ -> repo root

NUMERIC_USER = re.compile(r"^[1-9][0-9]*:[1-9][0-9]*$")


class _TagTolerantLoader(yaml.SafeLoader):
    """SafeLoader that tolerates Compose's custom merge tags (!reset, !override)."""


_TagTolerantLoader.add_multi_constructor(
    "!",
    lambda loader, suffix, node: (
        loader.construct_scalar(node) if isinstance(node, yaml.ScalarNode) else None
    ),
)


def _load_compose(path: Path) -> dict:
    # _TagTolerantLoader subclasses yaml.SafeLoader (no arbitrary object construction);
    # ruff cannot see that through the subclass indirection.
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_TagTolerantLoader)  # noqa: S506


def test_npm_overlay_declares_numeric_user_for_every_service() -> None:
    compose = _load_compose(ROOT / "docker" / "docker-compose.npm.yml")
    for name, service in compose["services"].items():
        user = service.get("user")
        assert user is not None, f"{name} must declare a numeric user in the NPM overlay"
        assert NUMERIC_USER.match(str(user)), (
            f"{name} declares user={user!r}; the deploy contract requires "
            "'<uid>:<gid>' with both non-root and numeric"
        )


def test_npm_overlay_declares_expose_for_the_container_port() -> None:
    """The fleet controller's validate-deployed-overlay gate refuses a rendered model
    with no `expose` entry naming the image's container port: an undeclared port reads
    as 'exposed ports differ from Compose'. docker-compose.npm.yml is standalone with
    no published host `ports` (NPM handles routing), so it declares `expose: ["8000"]`."""
    compose = _load_compose(ROOT / "docker" / "docker-compose.npm.yml")
    service = compose["services"]["stringdb-link"]
    assert "ports" not in service
    assert [str(port) for port in service.get("expose") or []] == ["8000"]


def test_npm_overlay_conforms_to_deploy_contract_v1() -> None:
    release_config = json.loads((ROOT / "container-release.json").read_text(encoding="utf-8"))
    assert release_config["service"]["deployed_compose_files"] == ["docker/docker-compose.npm.yml"]

    raw_text = (ROOT / "docker" / "docker-compose.npm.yml").read_text(encoding="utf-8")
    assert "!reset" not in raw_text
    assert "!override" not in raw_text

    compose = _load_compose(ROOT / "docker" / "docker-compose.npm.yml")
    assert compose["name"] == "stringdb-link"

    service = compose["services"]["stringdb-link"]
    assert service["image"] == "${GF_IMAGE:-${STRINGDB_LINK_IMAGE}}"
    assert "build" not in service
    assert service["restart"] == "unless-stopped"
    assert service["networks"] == ["npm_shared"]
    assert list(compose["networks"]) == ["npm_shared"]
    assert compose["networks"]["npm_shared"]["external"] is True


def test_release_compose_files_never_declare_user() -> None:
    release_config = json.loads((ROOT / "container-release.json").read_text(encoding="utf-8"))
    for rel_path in release_config["service"]["compose_files"]:
        compose = _load_compose(ROOT / rel_path)
        for name, service in compose["services"].items():
            assert "user" not in service, (
                f"{name} in {rel_path} declares 'user'; the release Compose gate "
                "(container_release.py validate-compose) forbids it there"
            )
