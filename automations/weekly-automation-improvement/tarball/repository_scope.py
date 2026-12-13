import re


def resolve(config):
    scope = config.get("work_scope", "customer_stack")
    if scope != "customer_stack" or "repair_scope" in config:
        raise ValueError("Use work_scope=customer_stack with explicit repositories")
    repositories = config.get("repositories", {})
    if not isinstance(repositories, dict):
        raise ValueError(
            "repositories must map repository names to configuration objects"
        )
    names = [config["repository"], *repositories]
    if any(
        not isinstance(name, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", name)
        for name in names
    ):
        raise ValueError("Invalid repository slug")
    for name, source in repositories.items():
        identity = source.get("repository", name) if isinstance(source, dict) else None
        if not isinstance(identity, str) or identity.casefold() != name.casefold():
            raise ValueError(
                "Repository checkout configuration must match its catalog name"
            )
    return {"scope": scope, "repositories": sorted(set(names), key=str.casefold)}


def permits(policy, repository):
    return repository.casefold() in {name.casefold() for name in policy["repositories"]}
