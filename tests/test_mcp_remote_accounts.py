import logging
import os

import pytest

from accounts import DOMAIN, Account, Accounts, Owners, is_address, mask, read_tenants_file
from app.tenants import DOMAIN as SERVICE_DOMAIN
from errors import ConfigError
from tests.conftest import key_hash, tenants_for, write_tenants_file
from tests.mcp_remote import rewrite_tenants

TENANTS = {
    "acme": {
        "api_keys": [key_hash("acme-key")],
        "emails": [" Team@Acme.example ", "ops@acme.example"],
        "domains": [" Acme.Example "],
        "transcribe": True,
        "publish": True,
    },
    "studio": {
        "api_keys": [key_hash("studio-key")],
        "emails": ["hello@studio.example", "max@acme.example"],
        "domains": ["studio.example"],
    },
    "solo": {"api_keys": [key_hash("solo-key")]},
}


def tenants_file(tmp_path, tenants=None):
    return write_tenants_file(tmp_path / "tenants.toml", TENANTS if tenants is None else tenants)


def test_the_service_and_the_server_read_a_tenants_file_alike(tmp_path):
    path = tenants_file(tmp_path)
    directory = tenants_for(tenants_file=path)
    owners = read_tenants_file(path)
    assert owners.addresses == {
        address: tenant.name for tenant in directory.tenants for address in tenant.emails
    }
    assert owners.domains == {
        domain: tenant.name for tenant in directory.tenants for domain in tenant.domains
    }
    assert owners == Owners(
        addresses={
            "team@acme.example": "acme",
            "ops@acme.example": "acme",
            "hello@studio.example": "studio",
            "max@acme.example": "studio",
        },
        domains={"acme.example": "acme", "studio.example": "studio"},
    )


def test_both_parsers_spell_a_domain_alike():
    assert DOMAIN.pattern == SERVICE_DOMAIN.pattern


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("acme.example", "acme.example"),
        (" Sub.Acme.Example ", "sub.acme.example"),
        ("xn--mnchen-3ya.example", "xn--mnchen-3ya.example"),
        ("1-2.example", "1-2.example"),
        ("acme", None),
        ("@acme.example", None),
        ("*.acme.example", None),
        ("team@acme.example", None),
        ("acme.example.", None),
        (".acme.example", None),
        ("acme..example", None),
        ("-acme.example", None),
        ("acme-.example", None),
        ("münchen.example", None),
        ("acme example", None),
        ("", None),
    ],
)
def test_the_service_and_the_server_take_and_refuse_the_same_domains(tmp_path, entry, expected):
    path = tenants_file(tmp_path, {"acme": {"domains": [entry]}})
    try:
        service = tenants_for(tenants_file=path).get("acme").domains
    except RuntimeError:
        service = ()
    try:
        server = tuple(read_tenants_file(path).domains)
    except ConfigError:
        server = ()
    assert service == server == ((expected,) if expected else ())


@pytest.mark.parametrize(
    ("tenants", "expected"),
    [
        ({"acme": {"emails": "team@acme.example"}}, "must list its emails as strings"),
        ({"acme": {"emails": ["nobody"]}}, "not an email address (entry 1)"),
        ({"acme": {"emails": ["a@b.example", "A@B.example"]}}, "lists an email address twice"),
        (
            {"acme": {"emails": ["a@b.example"]}, "studio": {"emails": ["a@b.example"]}},
            "shares an email address with tenant 'acme'",
        ),
        ({"Acme": {"emails": ["a@b.example"]}}, "The tenant name 'Acme'"),
        ({"acme": {"domains": "b.example"}}, "must list its domains as strings"),
        ({"acme": {"domains": ["a@b.example"]}}, "no domain name (entry 1)"),
        ({"acme": {"domains": ["b.example", "B.example"]}}, "lists the domain 'b.example' twice"),
        (
            {"acme": {"domains": ["b.example"]}, "studio": {"domains": ["b.example"]}},
            "shares the domain 'b.example' with tenant 'acme'",
        ),
    ],
)
def test_an_invalid_tenants_file_is_refused_without_naming_an_address(tmp_path, tenants, expected):
    path = tenants_file(tmp_path, tenants)
    with pytest.raises(ConfigError) as caught:
        read_tenants_file(path)
    assert expected in str(caught.value)
    assert str(caught.value).startswith(f"{path}: ")
    assert "a@b.example" not in str(caught.value)


def test_a_file_without_tenants_or_toml_is_refused(tmp_path):
    path = tmp_path / "tenants.toml"
    path.write_text("[other]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="declares no tenant"):
        read_tenants_file(path)
    path.write_text("[tenants.acme\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        read_tenants_file(path)


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="does not exist"):
        Accounts.from_file(tmp_path / "nope.toml")


def test_the_short_form_maps_every_address_to_default():
    accounts = Accounts.from_addresses(["a@b.example", "c@d.example"])
    assert accounts.tenant_of("c@d.example") == "default"
    assert accounts.tenant_of("x@y.example") is None
    assert accounts.tenant_of("x@d.example") is None


def test_a_listed_address_wins_over_a_domain(tmp_path):
    accounts = Accounts.from_file(tenants_file(tmp_path))
    assert accounts.find("max@acme.example") == Account("studio")
    assert accounts.find("team@acme.example") == Account("acme")
    assert accounts.find("anyone@acme.example") == Account("acme", "acme.example")
    assert accounts.tenant_of("anyone@acme.example") == "acme"


def test_an_alias_of_a_listed_address_belongs_to_the_domain(tmp_path):
    accounts = Accounts.from_file(tenants_file(tmp_path))
    assert accounts.find("max+cards@acme.example") == Account("acme", "acme.example")


@pytest.mark.parametrize(
    "address",
    [
        "anyone@sub.acme.example",
        "anyone@notacme.example",
        "anyone@acme.example.evil.example",
        "jürgen@acme.example",
        "@acme.example",
        "acme.example",
        "",
    ],
)
def test_a_domain_takes_no_subdomain_no_lookalike_and_no_refused_address(tmp_path, address):
    accounts = Accounts.from_file(tenants_file(tmp_path))
    assert accounts.find(address) is None


def test_the_domains_are_named_in_the_log_when_the_file_is_read(tmp_path, caplog):
    with caplog.at_level(logging.INFO):
        Accounts.from_file(tenants_file(tmp_path))
    lines = [record.getMessage() for record in caplog.records]
    assert any("Read 4 addresses and 2 domains of 2 tenants from " in line for line in lines)
    assert "Addresses of acme.example may sign in for tenant acme." in lines
    assert "Addresses of studio.example may sign in for tenant studio." in lines


def test_a_changed_file_applies_at_the_next_lookup(tmp_path):
    path = tenants_file(tmp_path)
    accounts = Accounts.from_file(path)
    assert accounts.tenant_of("hello@studio.example") == "studio"
    rewrite_tenants(path, {"acme": {"emails": ["hello@studio.example"]}})
    assert accounts.tenant_of("hello@studio.example") == "acme"
    assert accounts.tenant_of("team@acme.example") is None
    assert accounts.tenant_of("anyone@acme.example") is None


def test_an_invalid_change_keeps_the_addresses_read_before(tmp_path, caplog):
    path = tenants_file(tmp_path)
    accounts = Accounts.from_file(path)
    stamp = path.stat().st_mtime_ns
    path.write_text("[tenants.acme\n", encoding="utf-8")
    os.utime(path, ns=(stamp + 2_000_000_000, stamp + 2_000_000_000))
    with caplog.at_level(logging.WARNING):
        assert accounts.tenant_of("team@acme.example") == "acme"
        assert accounts.tenant_of("team@acme.example") == "acme"
    warnings = [record for record in caplog.records if "not taken" in record.getMessage()]
    assert len(warnings) == 1


def test_a_vanished_file_keeps_the_addresses_read_before(tmp_path):
    path = tenants_file(tmp_path)
    accounts = Accounts.from_file(path)
    path.unlink()
    assert accounts.tenant_of("team@acme.example") == "acme"


def test_an_address_the_sign_in_cannot_take_is_reported_masked(tmp_path, caplog):
    path = tenants_file(tmp_path, {"acme": {"emails": ["jürgen@acme.example"]}})
    with caplog.at_level(logging.WARNING):
        Accounts.from_file(path)
    lines = [record.getMessage() for record in caplog.records]
    assert any("j…@acme.example" in line and "acme" in line for line in lines)
    assert not any("jürgen" in line for line in lines)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("team@acme.example", True),
        ("first.last+tag@sub.acme.example", True),
        ("team@acme", False),
        ("team@@acme.example", False),
        ("team acme@acme.example", False),
        ("team@acme.example\r\nbcc: x@y.example", False),
        ("jürgen@acme.example", False),
        ("team@-acme.example", False),
        ("a" * 250 + "@b.example", False),
    ],
)
def test_a_typed_address_must_be_plain(value, expected):
    assert is_address(value) is expected


def test_an_address_is_masked_to_its_first_letter_and_domain():
    assert mask("team@acme.example") == "t…@acme.example"
