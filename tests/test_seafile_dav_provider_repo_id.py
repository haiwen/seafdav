"""Regression tests for ID-based library paths on the WebDAV root."""

import pytest

pytest.importorskip("seaserv")
pytest.importorskip("seafobj")

from wsgidav import seafile_dav_provider as seafdav
from wsgidav.dav_error import HTTP_NOT_FOUND, DAVError


class FakeRepo:
    def __init__(self, name, repo_id):
        self.name = name
        self.id = repo_id
        self.repo_id = repo_id


def install_repos(monkeypatch, repos):
    monkeypatch.setattr(seafdav, "getAccessibleRepos", lambda *a, **kw: repos)


def make_root(monkeypatch, repos):
    install_repos(monkeypatch, repos)
    monkeypatch.setattr(seafdav, "get_repo_root_seafdir", lambda repo: object())
    return seafdav.RootResource("alice", {"wsgidav.provider": None})


def get_repo(repo_id):
    return seafdav.getRepoById(repo_id, "alice", "", False)


def test_library_resolves_by_id(monkeypatch):
    repo = FakeRepo("alpha", "a" * 36)
    install_repos(monkeypatch, [repo])
    assert get_repo(repo.id) is repo


def test_duplicate_names_resolve_by_id_regardless_of_order(monkeypatch):
    a = FakeRepo("alpha", "a" * 36)
    b = FakeRepo("alpha", "b" * 36)
    for order in ([a, b], [b, a]):
        install_repos(monkeypatch, order)
        assert get_repo(a.id) is a
        assert get_repo(b.id) is b


@pytest.mark.parametrize(
    "path_name",
    [
        "alpha",
        "alpha-aaaaaa",
        "alpha-" + "a" * 36,
        "a" * 36 + "-" + "a" * 36,
    ],
)
def test_names_and_old_alias_forms_are_not_resolved(monkeypatch, path_name):
    repo = FakeRepo("alpha", "a" * 36)
    install_repos(monkeypatch, [repo])
    with pytest.raises(DAVError) as exc:
        get_repo(path_name)
    assert exc.value.value == HTTP_NOT_FOUND


def test_unknown_id_is_not_found(monkeypatch):
    install_repos(monkeypatch, [FakeRepo("alpha", "a" * 36)])
    with pytest.raises(DAVError) as exc:
        get_repo("f" * 36)
    assert exc.value.value == HTTP_NOT_FOUND


def test_only_accessible_repos_can_be_resolved(monkeypatch):
    other = FakeRepo("secret", "b" * 36)
    install_repos(monkeypatch, [FakeRepo("alpha", "a" * 36)])
    with pytest.raises(DAVError) as exc:
        get_repo(other.id)
    assert exc.value.value == HTTP_NOT_FOUND


def test_root_lists_ids_and_uses_names_only_for_display(monkeypatch):
    a = FakeRepo("alpha", "a" * 36)
    b = FakeRepo("alpha", "b" * 36)
    root = make_root(monkeypatch, [b, a])
    members = root.get_member_list()
    assert [m.name for m in members] == [b.id, a.id]
    assert [m.path for m in members] == ["/" + b.id, "/" + a.id]
    assert [m.get_display_name() for m in members] == ["alpha", "alpha"]
    assert root.get_member_names() == [b.id, a.id]
    assert get_repo(members[0].name) is b
    assert get_repo(members[1].name) is a


def test_unique_library_is_also_listed_by_id(monkeypatch):
    a = FakeRepo("alpha", "a" * 36)
    root = make_root(monkeypatch, [a])
    members = root.get_member_list()
    assert [m.name for m in members] == [a.id]
    assert root.get_member_names() == [a.id]
    assert members[0].get_display_name() == "alpha"


def test_nested_folder_keeps_its_own_display_name(monkeypatch):
    repo = FakeRepo("alpha", "a" * 36)
    environ = {"wsgidav.provider": None}
    subdir = seafdav.SeafDirResource(
        "/" + repo.id + "/subdir", repo, "/subdir", object(), environ
    )
    assert subdir.get_display_name() == "subdir"


def test_root_member_resolves_by_id_only(monkeypatch):
    a = FakeRepo("alpha", "a" * 36)
    root = make_root(monkeypatch, [a])
    member = root.get_member(a.id)
    assert member.repo is a
    assert member.name == a.id
    assert member.get_display_name() == "alpha"
    with pytest.raises(DAVError) as exc:
        root.get_member("alpha")
    assert exc.value.value == HTTP_NOT_FOUND


def test_id_path_wins_over_a_library_with_that_name(monkeypatch):
    owner = FakeRepo("alpha", "a" * 36)
    lookalike = FakeRepo(owner.id, "b" * 36)
    install_repos(monkeypatch, [lookalike, owner])
    assert get_repo(owner.id) is owner
    assert get_repo(lookalike.id) is lookalike


def test_resolve_path_uses_id(monkeypatch):
    repo = FakeRepo("alpha", "a" * 36)
    install_repos(monkeypatch, [repo])
    monkeypatch.setattr(seafdav, "get_repo_root_seafdir", lambda r: object())
    got_repo, rel_path, obj = seafdav.resolvePath("/" + repo.id, "alice", "", False)
    assert got_repo is repo
    assert rel_path == ""
    with pytest.raises(DAVError) as exc:
        seafdav.resolvePath("/alpha", "alice", "", False)
    assert exc.value.value == HTTP_NOT_FOUND


def test_seafile_provider_constructor_has_no_show_repo_id(monkeypatch, tmp_path):
    monkeypatch.setattr(seafdav, "SEAFILE_DATA_DIR", str(tmp_path))
    provider = seafdav.SeafileProvider()
    assert not hasattr(provider, "show_repo_id")


def test_load_seafile_settings_ignores_removed_show_repo_id(monkeypatch, tmp_path):
    from wsgidav.server import server_cli

    calls = []

    class FakeProvider:
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(server_cli, "SeafileProvider", FakeProvider)
    conf = tmp_path / "seafdav.conf"
    conf.write_text("[WEBDAV]\nshow_repo_id = false\n")
    monkeypatch.setenv("SEAFDAV_CONF", str(conf))

    config = {}
    server_cli._loadSeafileSettings(config)

    assert calls == [((), {})]
    assert "/seafdav" in config["provider_mapping"]
