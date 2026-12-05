import logging
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from errors import ConfigError

logger = logging.getLogger(__name__)

SHORT_FORM_TENANT = "default"
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
# The form app/tenants.py accepts in the tenants file; both must read a file the same way.
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
HOST = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
# The stricter form a typed address must have before it goes anywhere near a mail header.
ADDRESS = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@" + HOST)
DOMAIN = re.compile(HOST)
MAX_ADDRESS_LENGTH = 254


def normalize(value: str) -> str:
    return value.strip().lower()


def is_address(value: str) -> bool:
    return len(value) <= MAX_ADDRESS_LENGTH and ADDRESS.fullmatch(value) is not None


def mask(address: str) -> str:
    name, _, domain = address.partition("@")
    return f"{name[:1]}…@{domain}"


@dataclass(frozen=True)
class Owners:
    """The tenant of every address and of every domain of a tenants file."""

    addresses: dict[str, str]
    domains: dict[str, str]


@dataclass(frozen=True)
class Account:
    """The tenant an address signs in for, and the domain that let it in, which is None for an
    address the tenants file lists."""

    tenant: str
    domain: str | None = None


def _listed(path: Path, name: str, entry: dict, key: str) -> list[str]:
    values = entry.get(key, [])
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ConfigError(f"{path}: Tenant {name!r} must list its {key} as strings.")
    return [normalize(value) for value in values]


def read_tenants_file(path: Path) -> Owners:
    """Every address and every domain of the tenants file with its tenant. Messages never name an
    address."""
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except FileNotFoundError:
        raise ConfigError(f"{path}: TENANTS_FILE names a file that does not exist.") from None
    except OSError as exc:
        raise ConfigError(f"{path}: The tenants file cannot be read: {exc.strerror}.") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: The tenants file is not valid TOML: {exc}.") from None

    table = raw.get("tenants")
    if not isinstance(table, dict) or not table:
        raise ConfigError(
            f"{path}: The tenants file declares no tenant. Add one as [tenants.<name>]."
        )
    addresses: dict[str, str] = {}
    domains: dict[str, str] = {}
    for name in sorted(table):
        entry = table[name]
        if not NAME.fullmatch(name):
            raise ConfigError(
                f"{path}: The tenant name {name!r} must use lowercase letters, digits and hyphens."
            )
        if not isinstance(entry, dict):
            raise ConfigError(
                f"{path}: Tenant {name!r} must be a table, written as [tenants.<name>]."
            )
        for position, address in enumerate(_listed(path, name, entry, "emails"), start=1):
            if not EMAIL.fullmatch(address):
                raise ConfigError(
                    f"{path}: Tenant {name!r} has an entry in emails that is not an email "
                    f"address (entry {position})."
                )
            owner = addresses.get(address)
            if owner == name:
                raise ConfigError(
                    f"{path}: Tenant {name!r} lists an email address twice (entry {position})."
                )
            if owner is not None:
                raise ConfigError(
                    f"{path}: Tenant {name!r} shares an email address with tenant {owner!r} "
                    f"(entry {position})."
                )
            addresses[address] = name
        for position, domain in enumerate(_listed(path, name, entry, "domains"), start=1):
            if not DOMAIN.fullmatch(domain):
                raise ConfigError(
                    f"{path}: Tenant {name!r} has an entry in domains that is no domain name "
                    f"(entry {position})."
                )
            owner = domains.get(domain)
            if owner == name:
                raise ConfigError(f"{path}: Tenant {name!r} lists the domain {domain!r} twice.")
            if owner is not None:
                raise ConfigError(
                    f"{path}: Tenant {name!r} shares the domain {domain!r} with tenant {owner!r}."
                )
            domains[domain] = name
    return Owners(addresses, domains)


def _stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        status = path.stat()
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size, status.st_ino


def _report(owners: Owners, path: Path) -> None:
    for address, tenant in owners.addresses.items():
        if not is_address(address):
            logger.warning(
                "Tenant %s has the address %s, which the sign-in does not accept: it takes "
                "plain ASCII addresses only.",
                tenant,
                mask(address),
            )
    logger.info(
        "Read %d addresses and %d domains of %d tenants from %s.",
        len(owners.addresses),
        len(owners.domains),
        len({*owners.addresses.values(), *owners.domains.values()}),
        path,
    )
    for domain, tenant in sorted(owners.domains.items()):
        logger.info("Addresses of %s may sign in for tenant %s.", domain, tenant)


class Accounts:
    """Maps an email address to its tenant: the tenant that lists the address, or else the one
    that enables its domain. A tenants file is read again when it changes; a changed file that is
    invalid or gone leaves what was read before in use."""

    def __init__(self, owners: Owners, path: Path | None = None):
        self._owners = owners
        self._path = path
        self._stamp = None if path is None else _stamp(path)

    @classmethod
    def from_file(cls, path: Path) -> "Accounts":
        stamp = _stamp(path)
        accounts = cls(read_tenants_file(path), path)
        accounts._stamp = stamp
        _report(accounts._owners, path)
        return accounts

    @classmethod
    def from_addresses(cls, addresses: Iterable[str]) -> "Accounts":
        return cls(Owners({address: SHORT_FORM_TENANT for address in addresses}, {}))

    def find(self, address: str) -> Account | None:
        self._refresh()
        tenant = self._owners.addresses.get(address)
        if tenant is not None:
            return Account(tenant)
        if not is_address(address):
            return None
        domain = address.rpartition("@")[2]
        tenant = self._owners.domains.get(domain)
        return None if tenant is None else Account(tenant, domain)

    def tenant_of(self, address: str) -> str | None:
        account = self.find(address)
        return None if account is None else account.tenant

    def _refresh(self) -> None:
        if self._path is None:
            return
        stamp = _stamp(self._path)
        if stamp == self._stamp:
            return
        self._stamp = stamp
        if stamp is None:
            logger.warning(
                "%s is gone; the addresses and domains read before stay in use.", self._path
            )
            return
        try:
            owners = read_tenants_file(self._path)
        except ConfigError as exc:
            logger.warning("The tenants file changed and is invalid, so it was not taken: %s", exc)
            return
        self._owners = owners
        _report(owners, self._path)
