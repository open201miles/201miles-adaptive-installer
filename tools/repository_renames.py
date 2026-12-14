"""Canonical URLs for the three explicitly migrated bound component providers."""

_PROVIDER_RENAMES = {
    "https://github.com/ellmos-ai/accounts-core": "https://github.com/open201miles/accounts-core.git",
    "https://github.com/ellmos-ai/sqlite-transit-sync": "https://github.com/open201miles/sqlite-transit-sync.git",
    "https://github.com/ellmos-ai/system-explorer": "https://github.com/open201miles/system-explorer.git",
}


def canonical_provider_url(repository: str) -> str:
    """Recognize only the former HTTPS URLs of these repository identities."""
    key = repository.strip().rstrip("/").removesuffix(".git").casefold()
    return _PROVIDER_RENAMES.get(key, repository)
