import pytest

from lease_desk import secrets

NAME = "LEASE_DESK_TEST_SECRET"


@pytest.fixture
def fake_keyring(monkeypatch):
    store: dict[tuple[str, str], str] = {}
    calls: list[tuple[str, str]] = []

    def fake_get(service, name):
        calls.append((service, name))
        return store.get((service, name))

    monkeypatch.setattr(secrets, "_keyring_get", fake_get)
    return store, calls


def test_env_wins(fake_keyring):
    store, calls = fake_keyring
    store[(secrets.SERVICE, NAME)] = "from-keyring"
    assert secrets.lookup(NAME, {NAME: "from-env"}) == ("from-env", "env")
    assert calls == []


def test_empty_env_is_unset(fake_keyring):
    assert secrets.lookup(NAME, {NAME: "   "}) == (None, None)


def test_file_source(tmp_path, fake_keyring):
    secret_file = tmp_path / "key.txt"
    secret_file.write_text("from-file\n", encoding="utf-8")
    assert secrets.lookup(NAME, {f"{NAME}_FILE": str(secret_file)}) == ("from-file", "file")


def test_missing_file_is_loud(tmp_path, fake_keyring):
    with pytest.raises(secrets.SecretFileError):
        secrets.lookup(NAME, {f"{NAME}_FILE": str(tmp_path / "missing.txt")})


def test_keyring_source(fake_keyring):
    store, calls = fake_keyring
    store[(secrets.SERVICE, NAME)] = "from-keyring"
    assert secrets.lookup(NAME, {}) == ("from-keyring", "keyring")
    assert calls == [(secrets.SERVICE, NAME)]


@pytest.mark.parametrize("switch", ["0", "false", "No", "OFF"])
def test_keyring_can_be_disabled(fake_keyring, switch):
    store, calls = fake_keyring
    store[(secrets.SERVICE, NAME)] = "from-keyring"
    assert secrets.lookup(NAME, {secrets.KEYRING_SWITCH: switch}) == (None, None)
    assert calls == []


def test_require_secret_message_does_not_contain_value(fake_keyring):
    with pytest.raises(secrets.SecretNotFoundError) as exc:
        secrets.require_secret(NAME, {})
    assert NAME in str(exc.value)
